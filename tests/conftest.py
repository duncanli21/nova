import dataclasses
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

# speakrail.config builds CFG from the environment when first imported, which can happen before
# nova_core/tests/conftest.py runs (a single file under tests/): point every home at a temp dir.
for _name in ("NOVA_HOME", "NOVA_CONFIG", "SPEAKRAIL_HOME", "SPEAKRAIL_CONFIG"):
    os.environ.pop(_name, None)
# Under `git rebase -x` or a hook, git exports its repository (GIT_DIR, GIT_INDEX_FILE, ...): a
# test's own `git init` and commits would reach that repository instead of the test's.
for _name in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[_name]
_TEMP_HOME = tempfile.mkdtemp(prefix="nova-pytest-")
os.environ["HOME"] = _TEMP_HOME


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEMP_HOME, ignore_errors=True)


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "import_rules.py"


@pytest.fixture(scope="session")
def import_rules():
    """scripts/ is not a package, so load the module by path."""
    spec = importlib.util.spec_from_file_location("import_rules", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _a_task_registry_per_test(monkeypatch):
    """The hand-off registry lives as long as the server, ids counting on across sessions: each
    test is a server's life of its own (nova_core/tests resets it in each file's own fixtures)."""
    from speakrail.harness import handoffs

    monkeypatch.setattr(handoffs, "_registry", None)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_for_host: the test runs the real gpus.Placement.for_host (it fakes what that calls)",
    )


@pytest.fixture(autouse=True)
def _no_real_gpu_probe(request, monkeypatch):
    """The GPU readings start empty, so a server start's first reading in its thread runs no
    nvidia-smi or lspci of this machine (a test's assertion that nothing was started would race
    that thread); a Supervisor made without a placement gets an empty one. Same stub as
    nova_core/tests/conftest.py; a test of for_host itself opts out with real_for_host."""
    from speakrail import gpu_stats, gpus

    monkeypatch.setattr(gpus, "NVIDIA_SMI", str(Path(_TEMP_HOME) / "no-nvidia-smi"))
    monkeypatch.setattr(gpu_stats, "STATS", gpu_stats.GpuStats(list))
    if request.node.get_closest_marker("real_for_host"):
        return
    monkeypatch.setattr(gpus.Placement, "for_host", staticmethod(lambda: gpus.Placement("")))


class _SavesInLine:
    """a spoken voice pick is saved on a worker thread; here it runs where it is asked, so a test
    reads the file at once (a test of the thread puts a real executor back)"""

    def submit(self, fn, *args):
        from concurrent.futures import Future

        done = Future()
        try:
            done.set_result(fn(*args))
        except BaseException as error:  # noqa: BLE001 - what the executor would have kept
            done.set_exception(error)
        return done


@pytest.fixture(autouse=True)
def _voice_picks_saved_in_line(monkeypatch):
    from speakrail.harness import drawer

    monkeypatch.setattr(drawer, "_SAVER", _SavesInLine())


@pytest.fixture
def cfg(monkeypatch):
    """cfg(**changes): replace speakrail.config.CFG and every module's copy of it for one test.

    A module first imported during the test (a lazy import) takes the test's copy and monkeypatch
    does not know it, so afterwards every module still holding one of the copies gets the original
    back. Same job as the `cfg` fixture in nova_core/tests/conftest.py (a different test tree, so
    a copy: keep them alike).
    """
    from speakrail import config

    original = config.CFG
    current, made = original, []

    def apply(**changes):
        nonlocal current
        old, current = current, dataclasses.replace(current, **changes)
        for mod in list(sys.modules.values()):
            if getattr(mod, "__name__", "").startswith("speakrail") and (
                getattr(mod, "CFG", None) is old
            ):
                monkeypatch.setattr(mod, "CFG", current)
        made.append(current)
        return current

    yield apply
    for mod in list(sys.modules.values()):
        if getattr(mod, "__name__", "").startswith("speakrail") and any(
            getattr(mod, "CFG", None) is m for m in made
        ):
            mod.CFG = original

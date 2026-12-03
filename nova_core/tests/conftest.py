"""pytest setup. Isolation first: speakrail.config.CFG is built from the environment at the FIRST import of speakrail (test_config.py,
alphabetically first), so the home-derived directories are pointed at a throw-away tempdir here, before anything imports speakrail. Without
this a test that drives the supervisor / lifecycle ran against a real home folder (~/.nova or ~/.speakrail) and stopped live engines."""

import os
import pwd
import tempfile
from pathlib import Path

_REAL_USER_HOME = Path(
    pwd.getpwuid(os.getuid()).pw_dir
)  # from the password database: HOME is replaced below
REAL_HOMES = (_REAL_USER_HOME / ".nova", _REAL_USER_HOME / ".speakrail")
# where those files are, taken from the environment first so a run can point elsewhere; read before the clean-up below
_PORT_REPO = Path(
    os.environ.get("SPEAKRAIL_PORT_REPO") or _REAL_USER_HOME / "voice" / "speakrail-port"
)
_PERSONA_DIR = Path(os.environ.get("PERSONA_DIR") or _PORT_REPO / "persona")
# the developer's own SPEAKRAIL_* settings (speakrail.env: wake word, max ctx, update check, memory paths ...) must not change test results
# NOVA_HOME beats SPEAKRAIL_HOME, and NOVA_CONFIG names a file: neither may come from the developer's shell
for _k in [
    k
    for k in os.environ
    if k.startswith(("SPEAKRAIL_", "NOVA_"))
    and k not in ("SPEAKRAIL_TOKENIZER_DIR", "SPEAKRAIL_ENGINES_PATH")
]:
    del os.environ[_k]
# under `git rebase -x` or a hook git exports its repository (GIT_DIR, GIT_INDEX_FILE ...): a test's own git repo would reach that one
for _k in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[_k]
_ISO = Path(tempfile.mkdtemp(prefix="speakrail-pytest-"))
os.environ["HOME"] = str(
    _ISO / "user"
)  # Path.home() and ~ must not reach the real one, whatever the code under test expands
if _PERSONA_DIR.is_dir():
    os.environ["PERSONA_DIR"] = str(
        _PERSONA_DIR
    )  # these tests read persona files that are not in this repository yet
for _var, _sub in (("SPEAKRAIL_HOME", "home"), ("SESSIONS_DIR", "sessions")):
    os.environ[_var] = str(_ISO / _sub)

import dataclasses
import sys

import pytest


@pytest.fixture
def port_checkout():
    """skip a test that reads the persona and prompt-template files, which are not in this repository yet"""
    from speakrail import config

    if not (_PORT_REPO.is_dir() and Path(config.CFG.persona_dir).is_dir()):
        pytest.skip(
            "needs the persona and prompt-template files, which are not in this repository yet"
        )


@pytest.fixture
def cfg(monkeypatch):
    """cfg(**changes): replace settings (speakrail.config.CFG and the CFG every module imported) for the rest of one test
    (tests/conftest.py has the same fixture for the top-level tests: keep them alike)"""
    from speakrail import config

    original = config.CFG
    state = {"cur": original, "made": []}

    def apply(**changes):
        old, new = state["cur"], dataclasses.replace(state["cur"], **changes)
        for mod in list(sys.modules.values()):
            if (
                getattr(mod, "__name__", "").startswith("speakrail")
                and getattr(mod, "CFG", None) is old
            ):
                monkeypatch.setattr(mod, "CFG", new)
        state["cur"] = new
        state["made"].append(new)
        return new

    yield apply
    # a module first imported during the test (a lazy import) took the test's copy and monkeypatch does not know it
    for mod in list(sys.modules.values()):
        if getattr(mod, "__name__", "").startswith("speakrail") and any(
            getattr(mod, "CFG", None) is m for m in state["made"]
        ):
            mod.CFG = original


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_for_host: the test runs the real gpus.Placement.for_host (it fakes what that calls)",
    )


@pytest.fixture(autouse=True)
def _no_real_gpu_probe(request, monkeypatch):
    """a Supervisor made without a placement gets an empty one, so no test runs this machine's hardware probes or vulkaninfo
    (they load every GPU driver); a test of for_host itself opts out with @pytest.mark.real_for_host. nvidia-smi is never
    this machine's: a placement or memory reading a test did not fake finds no such program."""
    from speakrail import gpu_stats, gpus

    monkeypatch.setattr(gpus, "NVIDIA_SMI", str(_ISO / "no-nvidia-smi"))
    monkeypatch.setattr(
        gpu_stats, "STATS", gpu_stats.GpuStats(list)
    )  # the machine's cards are never read: no sysfs, no lspci
    if request.node.get_closest_marker("real_for_host"):
        return
    monkeypatch.setattr(gpus.Placement, "for_host", staticmethod(lambda: gpus.Placement("")))


@pytest.fixture(scope="session", autouse=True)
def _never_the_real_home():
    """fail fast, before any test runs, if the settings point into a real home folder (~/.nova or ~/.speakrail)"""
    from speakrail import config

    for name in ("home", "sessions_dir", "plugin_data_dir"):
        v = getattr(config.CFG, name)
        if v:
            p = Path(v).expanduser().resolve()
            for real in REAL_HOMES:
                assert real.resolve() not in (p, *p.parents), (
                    f"CFG.{name} = {p} is under the real {real}: tests must not touch it"
                )
    yield

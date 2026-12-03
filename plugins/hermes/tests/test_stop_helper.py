"""stop_helper.py, the script Nova runs with Hermes' own Python to ask Hermes' gateway to stop a
session's turn. Hermes is never run here: each test writes a fake Hermes install (`hermes_cli` and
`hermes_constants`, with the names and shapes hermes-stop-facts.md gives for the real ones, and a
`hermes_bootstrap` that alone makes a dependency of the client importable, from a folder beside
the install) into a folder of tmp_path, which the script gets as `--root`, and records every call
it gets; the script runs as its own process with `-I`, as Nova runs it, except where a test needs
its time limit shortened."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parent.parent
SCRIPT = FOLDER / "stop_helper.py"
SID = "20261126_101500_abcd"
MARKER = "zq-private-41 /some/private/path"
HOME = "/srv/hermes-home"
# far past what a run of the script takes, so a hang fails the test rather than holding it
RUN_LIMIT_S = 20

# Shared by the fake modules: what spec.json says, and a note of each call in calls.jsonl.
FAKE_BASE = """import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = json.loads((HERE / "spec.json").read_text())


def note(*call):
    with open(HERE / "calls.jsonl", "a") as f:
        f.write(json.dumps(call) + "\\n")


def fail(said):
    from hermes_cli import gateway_client, gateway_runtime_discovery

    kind, *args = said
    errors = {
        "rpc": gateway_client.GatewayRPCError,
        "client": gateway_client.GatewayClientError,
        "discovery": gateway_runtime_discovery.DiscoveryError,
        "os": OSError,
        "timeout": TimeoutError,
        "runtime": RuntimeError,
    }
    raise errors[kind](*args)
"""

FAKE_CONSTANTS = """import sys
from _fake_hermes import SPEC, note


def get_hermes_home():
    note("home", sys.path[0])
    return SPEC["home"]
"""

FAKE_DISCOVERY = '''class DiscoveryError(Exception):
    """the gateway's control identity could not be read"""
'''

FAKE_RUNTIME = """import dataclasses, threading
from _fake_hermes import SPEC, fail, note


@dataclasses.dataclass
class GatewayDiscovery:
    state: str
    endpoint: object
    reason_code: str
    detail: str


def gateway_profile_home(home):
    return home + "/profile"


def discover_gateway_endpoint(profile_home, *, timeout=2.0):
    in_thread = threading.current_thread() is not threading.main_thread()
    note("discover", profile_home, timeout, in_thread)
    if "discover_raises" in SPEC:
        fail(SPEC["discover_raises"])
    endpoint = SPEC.get("endpoint")
    return GatewayDiscovery("ready" if endpoint else "absent", endpoint, "", "")
"""

FAKE_CLIENT = '''import asyncio
import _fake_dependency  # a third-party package of Hermes', importable only through its bootstrap
from _fake_hermes import SPEC, fail, note


class GatewayClientError(Exception):
    """the transport failed"""


class GatewayRPCError(Exception):
    """the owner refused; its code, when given, as an attribute"""

    def __init__(self, text, code=None):
        super().__init__(text)
        if code is not None:
            self.code = code


class _Client:
    async def rpc(self, method, **params):
        note("rpc", method, params)
        said = SPEC[method]
        if "print" in said:
            print(said["print"], flush=True)
        if said.get("hang"):
            await asyncio.sleep(3600)
        if "raise" in said:
            fail(said["raise"])
        return said["return"]


class _Connection:
    def __init__(self, kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        note("connect", self.kwargs)
        if "connect_raises" in SPEC:
            fail(SPEC["connect_raises"])
        return _Client()

    async def __aexit__(self, *exc):
        note("close")
        return False


def connect_gateway(*, endpoint=None, **kwargs):
    if endpoint is None:  # the real one then starts a gateway
        note("started a gateway")
    return _Connection({"endpoint": endpoint, **kwargs})
'''

# As Hermes' own: the only way its dependencies, in a folder of their own, become importable.
# What it found at import time goes to bootstrap.json, not calls.jsonl: it is no call of Hermes'.
FAKE_BOOTSTRAP = """import json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
seen = {"pinned": getattr(sys, "_hermes_pin_default_home", None), "first": sys.path[0]}
(HERE / "bootstrap.json").write_text(json.dumps(seen))
sys.path.append(str(HERE.parent / "hermes-dependencies"))
"""

FAKES = {
    "_fake_hermes.py": FAKE_BASE,
    "hermes_bootstrap.py": FAKE_BOOTSTRAP,
    "hermes_constants.py": FAKE_CONSTANTS,
    "hermes_cli/__init__.py": "",
    "hermes_cli/gateway_runtime_discovery.py": FAKE_DISCOVERY,
    "hermes_cli/gateway_runtime.py": FAKE_RUNTIME,
    "hermes_cli/gateway_client.py": FAKE_CLIENT,
}
DEPENDENCY = "_fake_dependency.py"
FAKE_MODULES = [
    n.removesuffix(".py").replace("/__init__", "").replace("/", ".") for n in [*FAKES, DEPENDENCY]
]

ENDPOINT = {"api_origin": "http://127.0.0.1:1", "ready": True}
# The real reply's `running` bool (hermes-stop-facts.md), with a few of its other keys.
RUNNING = {"session_id": SID, "execution_generation": 7, "running": True, "pending": []}
IDLE = {"session_id": SID, "execution_generation": 7, "running": False, "pending": []}
STOPPING = {"session.resume": {"return": RUNNING}, "session.interrupt": {"return": {}}}


def helper_module():
    """the script loaded as a module, for its constants and for a shortened time limit"""
    spec = importlib.util.spec_from_file_location("stop_helper_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def gateway(tmp_path):
    """make(**spec) -> the fake install's root, its dependencies in a folder beside it;
    `.calls()` reads what was asked, `.bootstrap()` what the bootstrap found (None when it was
    not imported). Whatever a test does, no call may have started a gateway."""
    root = tmp_path / "hermes-install"

    def make(**spec):
        (root / "hermes_cli").mkdir(parents=True)
        for name, text in FAKES.items():
            (root / name).write_text(text, encoding="utf-8")
        (root / "spec.json").write_text(json.dumps({"home": HOME, **spec}), encoding="utf-8")
        (tmp_path / "hermes-dependencies").mkdir()
        (tmp_path / "hermes-dependencies" / DEPENDENCY).write_text("", encoding="utf-8")
        return root

    def calls():
        f = root / "calls.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def bootstrap():
        f = root / "bootstrap.json"
        return json.loads(f.read_text()) if f.exists() else None

    make.calls = calls
    make.bootstrap = bootstrap
    yield make
    assert ["started a gateway"] not in calls()


def run_helper(root, args=None):
    """the script as Nova runs it: `-I`, the install's root as an argument, a bare environment"""
    env = {"PATH": os.environ.get("PATH", "")}
    args = ["--root", str(root), SID] if args is None else args
    argv = [sys.executable, "-I", str(SCRIPT), *args]
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=RUN_LIMIT_S)


def said(done) -> dict:
    """the one line the script printed, after checking it printed only that and exited 0"""
    assert done.returncode == 0
    lines = done.stdout.splitlines()
    assert len(lines) == 1, lines
    assert "Traceback" not in done.stderr
    return json.loads(lines[0])


def rpcs(gateway):
    return [c[1] for c in gateway.calls() if c[0] == "rpc"]


# ------------------------------------------------------------------ finding the gateway
def test_with_no_gateway_running_it_says_not_running_and_never_connects(gateway):
    root = gateway(endpoint=None)
    assert said(run_helper(root)) == {"stopped": True, "reason": "not_running"}
    assert [c[0] for c in gateway.calls()] == ["home", "discover"]


def test_it_looks_in_the_profile_home_of_hermes_home_off_the_event_loop_within_its_timeout(
    gateway,
):
    """as Hermes' own never-start caller: to_thread(discover_gateway_endpoint, home, 1.5)"""
    root = gateway(endpoint=None)
    said(run_helper(root))
    assert gateway.calls()[1] == ["discover", HOME + "/profile", 1.5, True]


def test_the_install_root_it_is_given_is_first_on_its_path(gateway):
    root = gateway(endpoint=None)
    said(run_helper(root))
    assert gateway.calls()[0] == ["home", str(root)]


def test_hermes_bootstrap_is_imported_after_the_root_and_makes_the_dependencies_importable(
    gateway,
):
    root = gateway(endpoint=ENDPOINT, **STOPPING)
    assert said(run_helper(root)) == {"stopped": True, "reason": "interrupted"}
    assert gateway.bootstrap()["first"] == str(root)


def test_the_bootstrap_runs_with_the_default_home_pinned(gateway):
    root = gateway(endpoint=None)
    said(run_helper(root))
    assert gateway.bootstrap()["pinned"] is True


def test_a_root_without_a_bootstrap_is_an_error_of_its_type(gateway):
    """even where Hermes' dependencies happen to be importable without it"""
    root = gateway(endpoint=ENDPOINT, **STOPPING)
    (root / "hermes_bootstrap.py").unlink()
    (root / DEPENDENCY).write_text("", encoding="utf-8")
    assert said(run_helper(root)) == {"stopped": False, "reason": "error:ModuleNotFoundError"}
    assert gateway.calls() == []


def test_a_running_turn_is_interrupted_with_the_generation_the_resume_gave(gateway):
    root = gateway(endpoint=ENDPOINT, **STOPPING)
    assert said(run_helper(root)) == {"stopped": True, "reason": "interrupted"}
    assert gateway.calls()[2:] == [
        ["connect", {"endpoint": ENDPOINT}],
        ["rpc", "session.resume", {"session_id": SID}],
        ["rpc", "session.interrupt", {"session_id": SID, "execution_generation": 7}],
        ["close"],
    ]


def test_an_idle_session_is_no_turn_and_still_asked_to_stop(gateway):
    answers = {"session.resume": {"return": IDLE}, "session.interrupt": {"return": {}}}
    root = gateway(endpoint=ENDPOINT, **answers)
    assert said(run_helper(root)) == {"stopped": True, "reason": "no_turn"}
    assert rpcs(gateway) == list(answers)


@pytest.mark.parametrize(
    "running",
    [None, 0, "false", "idle", {}],
    ids=["missing", "zero", "text-false", "text-idle", "a-dict"],
)
def test_only_running_false_is_no_turn_anything_else_is_interrupted(gateway, running):
    """the interrupt is sent either way; only the real bool False says no turn was running"""
    snapshot = {k: v for k, v in IDLE.items() if k != "running"}
    if running is not None:
        snapshot["running"] = running
    answers = {"session.resume": {"return": snapshot}, "session.interrupt": {"return": {}}}
    root = gateway(endpoint=ENDPOINT, **answers)
    assert said(run_helper(root)) == {"stopped": True, "reason": "interrupted"}
    assert rpcs(gateway) == list(answers)


# ------------------------------------------------------------------ refusals
@pytest.mark.parametrize(
    "refused",
    [["rpc", MARKER, "stale_generation"], ["rpc", "stale_generation"]],
    ids=["code", "text"],
)
def test_a_stale_generation_is_success(gateway, refused):
    """the turn ended between the resume and the interrupt: nothing is left to stop"""
    spec = {**STOPPING, "session.interrupt": {"raise": refused}}
    root = gateway(endpoint=ENDPOINT, **spec)
    assert said(run_helper(root)) == {"stopped": True, "reason": "stale"}


@pytest.mark.parametrize("method", ["session.resume", "session.interrupt"])
@pytest.mark.parametrize(
    "refused",
    [["rpc", MARKER, "admission_conflict"], ["rpc", MARKER], ["rpc", "not_found"]],
    ids=["code", "text", "not-found"],
)
def test_any_other_refusal_is_refused_without_its_text(gateway, method, refused):
    spec = {**STOPPING, method: {"raise": refused}}
    done = run_helper(gateway(endpoint=ENDPOINT, **spec))
    assert said(done) == {"stopped": False, "reason": "refused"}
    assert MARKER not in done.stdout + done.stderr
    assert gateway.calls()[-1] == ["close"]


# ------------------------------------------------------------------ failures: the type only
@pytest.mark.parametrize(
    "spec,reason",
    [
        ({"discover_raises": ["discovery", MARKER]}, "DiscoveryError"),
        ({"discover_raises": ["os", MARKER]}, "OSError"),
        ({"endpoint": ENDPOINT, "connect_raises": ["client", MARKER]}, "GatewayClientError"),
        (
            {"endpoint": ENDPOINT, "session.resume": {"raise": ["client", MARKER]}},
            "GatewayClientError",
        ),
        ({"endpoint": ENDPOINT, "session.resume": {"raise": ["timeout"]}}, "TimeoutError"),
        (
            {"endpoint": ENDPOINT, **STOPPING, "session.interrupt": {"raise": ["runtime", MARKER]}},
            "RuntimeError",
        ),
    ],
    ids=["discovery", "discover-os", "connect", "resume-transport", "resume-timeout", "interrupt"],
)
def test_an_exception_gives_its_type_only_never_its_text_or_a_traceback(gateway, spec, reason):
    done = run_helper(gateway(**spec))
    assert said(done) == {"stopped": False, "reason": f"error:{reason}"}
    assert MARKER not in done.stdout + done.stderr


def test_a_resume_without_a_generation_is_an_error_of_its_type(gateway):
    root = gateway(endpoint=ENDPOINT, **{"session.resume": {"return": {"running": True}}})
    assert said(run_helper(root)) == {"stopped": False, "reason": "error:KeyError"}
    assert rpcs(gateway) == ["session.resume"]


def test_a_root_without_hermes_is_an_import_error(tmp_path):
    """a bootstrap, but no Hermes modules beside it"""
    (tmp_path / "hermes_bootstrap.py").write_text(FAKE_BOOTSTRAP, encoding="utf-8")
    done = run_helper(tmp_path)
    assert said(done) == {"stopped": False, "reason": "error:ModuleNotFoundError"}
    assert (tmp_path / "bootstrap.json").exists()


@pytest.mark.parametrize(
    "module,keeps",
    [
        ("hermes_cli/gateway_runtime.py", "def gateway_profile_home(home):\n    return home\n"),
        ("hermes_cli/gateway_client.py", "def connect_gateway(**kwargs):\n    raise OSError\n"),
        ("hermes_constants.py", "VERSION = 2\n"),
    ],
    ids=["no-discover", "no-rpc-error", "no-home"],
)
def test_an_install_without_the_names_it_needs_is_an_attribute_error(gateway, module, keeps):
    """an upgrade that renamed them; nothing is connected to"""
    root = gateway(endpoint=ENDPOINT, **STOPPING)
    (root / module).write_text(keeps, encoding="utf-8")
    assert said(run_helper(root)) == {"stopped": False, "reason": "error:AttributeError"}
    assert "connect" not in [c[0] for c in gateway.calls()]


def test_what_the_client_prints_never_reaches_the_one_line(gateway):
    root = gateway(
        endpoint=ENDPOINT,
        **{
            "session.resume": {"return": RUNNING, "print": "connected"},
            "session.interrupt": {"return": {}, "print": '{"stopped": false}'},
        },
    )
    assert said(run_helper(root)) == {"stopped": True, "reason": "interrupted"}


@pytest.mark.parametrize(
    "args",
    [
        [],
        [SID],
        ["--root", "{root}"],
        ["--root", "{root}", SID, "extra"],
        ["--home", "{root}", SID],
        ["--root", "relative/root", SID],
        ["--root", "", SID],
    ],
    ids=["none", "no-root", "no-session", "extra", "other-flag", "relative-root", "empty-root"],
)
def test_anything_but_an_absolute_root_and_one_session_id_is_an_error_and_asks_nothing(
    gateway, args
):
    root = gateway(endpoint=ENDPOINT, **STOPPING)
    done = run_helper(root, [a.format(root=root) for a in args])
    assert said(done) == {"stopped": False, "reason": "error:ValueError"}
    assert gateway.calls() == []


def test_a_gateway_that_never_answers_is_given_up_within_the_scripts_own_limit(
    gateway, monkeypatch, capsys
):
    """the script's own bound, under Nova's: it still prints its line before Nova would kill it"""
    root = gateway(endpoint=ENDPOINT, **{**STOPPING, "session.interrupt": {"hang": 1}})
    module = helper_module()
    monkeypatch.setattr(module, "LIMIT_S", 0.5)
    monkeypatch.setattr(sys, "path", list(sys.path))  # the script puts the root first on it
    monkeypatch.setattr(sys, "_hermes_pin_default_home", None, raising=False)  # and pins this
    try:
        assert module.main(["stop_helper.py", "--root", str(root), SID]) == 0
    finally:
        for name in FAKE_MODULES:
            sys.modules.pop(name, None)
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line) == {"stopped": False, "reason": "error:TimeoutError"}
    assert gateway.calls()[-1] == ["close"]

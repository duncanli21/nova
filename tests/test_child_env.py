"""The one scrubbed environment every child process gets, and the manifest rule behind it."""

import ast
import os
from pathlib import Path

import pytest
from speakrail import config, config_moves, plugin_api, plugins

# The drops a Hermes child's environment gets on top of child_env's (the hermes plugin's ENV_DROP
# and ENV_DROP_KEYS, which the self_improve plugin copies): the form the hand-offs call it in.
HERMES_ENV_DROP = (
    "HERMES_SESSION_",
    "HERMES_UI_",
    "HERMES_RPC_",
    "HERMES_CRON_",
    "HERMES_KERNEL",
    "HERMES_DELEGATED",
    "_HERMES_",
)
HERMES_ENV_DROP_KEYS = ("AI_AGENT", "HERMES_AGENT")


def hermes_child_env() -> dict[str, str]:
    return plugin_api.child_env(drop_prefixes=HERMES_ENV_DROP, drop_keys=HERMES_ENV_DROP_KEYS)


def make(root, name, *, secrets, extra=""):
    """a plugin folder whose manifest lists `secrets` (a TOML list) and `extra` top-level lines;
    nothing imports it"""
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "A demo."\nversion = "0.1.0"\ncontacts = []\n'
        f"hosted_model = false\nsecrets = {secrets}\npython_requires = []\n{extra}[config]\n",
        encoding="utf-8",
    )


@pytest.fixture
def folder(tmp_path, monkeypatch, cfg):
    """a plugin folder with one manifest naming a secret, found through the `plugin_dirs` setting"""
    root = tmp_path / "plugins"
    make(root, "demo", secrets='["DEMO_KEY"]')
    cfg(plugin_dirs=str(root))
    return root


def test_the_always_dropped_names_are_absent(folder, monkeypatch):
    for name in ("NOVA_PLUGIN_DEMO_URL", "DEMO_KEY", "HA_URL", "SPEAKRAIL_REMINDERS"):
        monkeypatch.setenv(name, "x")
    for name in ("HOME_ADDRESS", "HOME_LAT", "HOME_LON", "KEEP_ME"):
        monkeypatch.setenv(name, "x")
    env = config.child_env()
    assert "KEEP_ME" in env
    for gone in (
        "NOVA_PLUGIN_DEMO_URL",
        "DEMO_KEY",
        "HA_URL",
        "SPEAKRAIL_REMINDERS",
        "HOME_ADDRESS",
        "HOME_LAT",
        "HOME_LON",
    ):
        assert gone not in env, gone


def test_the_moved_places_variables_and_a_places_setting_are_absent(folder, monkeypatch):
    names = ("TRANSITOUS_URL", "TRANSIT_WALK_MAX_KM", "NOVA_PLUGIN_PLACES_HOME_ADDRESS")
    for name in names:
        monkeypatch.setenv(name, "x")
    env = config.child_env()
    assert not set(names) & set(env)


def test_the_old_calendar_variables_are_absent(folder, monkeypatch):
    names = ("ICLOUD_USER", "ICLOUD_CALENDARS")
    for name in names:
        monkeypatch.setenv(name, "x")
    assert not set(names) & set(config.child_env())


def test_the_secret_of_a_plugin_that_is_off_is_dropped_too(folder, monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "x")
    assert "DEMO_KEY" not in config.child_env()


def test_the_secrets_of_a_plugin_that_is_found_but_skipped_are_dropped_too(
    tmp_path, monkeypatch, cfg
):
    first, second = tmp_path / "one", tmp_path / "two"
    make(first, "twice", secrets='["TWICE_KEY"]')  # found in two places: skipped
    make(second, "twice", secrets='["TWICE_KEY"]')
    make(first, "oddfield", secrets='["ODD_KEY"]', extra="unrelated = 1\n")  # unknown key
    make(first, "badconfig", secrets='["CONF_KEY"]')
    (first / "badconfig" / "plugin.toml").write_text(
        (first / "badconfig" / "plugin.toml").read_text(encoding="utf-8") + "key = {a = 1}\n",
        encoding="utf-8",
    )  # [config] must be flat
    (first / "mismatch").mkdir()
    (first / "mismatch" / "plugin.toml").write_text(
        'name = "other"\nsecrets = ["NAME_KEY"]\n', encoding="utf-8"
    )  # no other field, wrong name
    cfg(plugin_dirs=os.pathsep.join([str(first), str(second)]))
    names = ("TWICE_KEY", "ODD_KEY", "CONF_KEY", "NAME_KEY", "KEEP_ME")
    for name in names:
        monkeypatch.setenv(name, "x")
    env = config.child_env()
    assert [n for n in names if n in env] == ["KEEP_ME"]


def test_a_skipped_manifest_cannot_make_child_env_drop_a_system_variable(
    tmp_path, monkeypatch, cfg
):
    root = tmp_path / "plugins"
    make(root, "demo", secrets='["PATH", "LC_ALL", "REAL_KEY"]', extra="unrelated = 1\n")
    cfg(plugin_dirs=str(root))
    monkeypatch.setenv("REAL_KEY", "x")
    env = config.child_env()
    assert "PATH" in env and "REAL_KEY" not in env


CORE_SECRET_NAMES = (
    "SPEAKRAIL_ACCESS_KEY",
    "SPEAKRAIL_API_TOKEN",
)
# Core's until web search became a plugin (3c-b Task 5); the shipped web_search manifest names them.
WEB_SEARCH_SECRETS = ("SERPER_API_KEY", "BRAVE_API_KEY")


def test_core_secrets_are_the_secrets_core_reads_itself():
    assert config.CORE_SECRETS == CORE_SECRET_NAMES


def test_core_secrets_are_absent(folder, monkeypatch):
    for name in (*CORE_SECRET_NAMES, *WEB_SEARCH_SECRETS):
        monkeypatch.setenv(name, "fake-marker")
    monkeypatch.setenv("KEEP_ME", "x")
    env = config.child_env()
    # names only, so a failure never prints this machine's environment
    kept = [n for n in ("KEEP_ME", *CORE_SECRET_NAMES, *WEB_SEARCH_SECRETS) if n in env]
    assert kept == ["KEEP_ME"]


def test_the_hand_off_environments_drop_core_secrets(monkeypatch):
    for name in CORE_SECRET_NAMES:
        monkeypatch.setenv(name, "fake-marker")
    monkeypatch.setenv("KEEP_ME", "1")
    for env in (hermes_child_env(),):
        assert [k for k in ("KEEP_ME", *CORE_SECRET_NAMES) if k in env] == ["KEEP_ME"]


def test_the_hosted_model_key_reaches_no_child_through_the_shipped_manifest(monkeypatch, cfg):
    """FIREWORKS_API_KEY left CORE_SECRETS when the shipped fireworks manifest named it: the default
    plugin folders (the clone's among them) keep it from every child, the plugin off"""
    cfg(plugin_dirs="")
    monkeypatch.setenv("FIREWORKS_API_KEY", "fake-marker")
    monkeypatch.setenv("KEEP_ME", "1")
    assert "FIREWORKS_API_KEY" not in config.CORE_SECRETS
    for env in (
        config.child_env(),
        plugin_api.child_env(),
        hermes_child_env(),
    ):
        assert [k for k in ("KEEP_ME", "FIREWORKS_API_KEY") if k in env] == ["KEEP_ME"]


def test_a_core_secret_can_still_be_handed_to_a_child_through_set_vars(folder, monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "fake-parent")
    assert plugin_api.child_env(BRAVE_API_KEY="fake-given")["BRAVE_API_KEY"] == "fake-given"


# One variable of every class: what survives (ordinary ones and look-alikes of a core secret),
# what child_env dropped before (NOVA_PLUGIN_*, a manifest secret, moved variables) and the five.
FIXED_ENVIRONMENT = {
    "PATH": "/usr/bin",
    "HOME": "/home/fake",
    "LANG": "C",
    "KEEP_ME": "fake-keep",
    "NOVA_HOME": "/home/fake/.nova",
    "SPEAKRAIL_TOKENIZER_DIR": "/fake/tokenizer",
    "ANTHROPIC_API_KEY": "fake-anthropic",
    "NOVA_PLUGIN_DEMO_URL": "fake-url",
    "DEMO_KEY": "fake-demo",
    "HA_URL": "fake-ha",
    "HOME_LAT": "1",
    "SPEAKRAIL_MEMORY_MODEL": "fake-model",
    "SPEAKRAIL_ACCESS_KEY": "fake-access",
    "SPEAKRAIL_API_TOKEN": "fake-token",
    "SERPER_API_KEY": "fake-serper",
    "BRAVE_API_KEY": "fake-brave",
    "FIREWORKS_API_KEY": "fake-fireworks",
    "SPEAKRAIL_ACCESS_KEY_FILE": "/fake/key-file",
    "MY_BRAVE_API_KEY": "fake-mine",
    "SERPER_API_KEY_OLD": "fake-old",
    "SPEAKRAIL_API_TOKENS": "fake-tokens",
    "speakrail_access_key": "fake-lower",
}
DROPPED_BEFORE = {
    "NOVA_PLUGIN_DEMO_URL",
    "DEMO_KEY",
    "HA_URL",
    "HOME_LAT",
    "SPEAKRAIL_MEMORY_MODEL",
}


def test_only_the_core_secrets_are_newly_dropped_from_a_fixed_environment(folder, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(FIXED_ENVIRONMENT))
    env = config.child_env()
    # FIREWORKS_API_KEY: a core secret before; the shipped fireworks manifest names it now, as
    # the shipped web_search manifest names SERPER_API_KEY and BRAVE_API_KEY
    dropped = DROPPED_BEFORE | {*CORE_SECRET_NAMES, *WEB_SEARCH_SECRETS, "FIREWORKS_API_KEY"}
    assert sorted(set(FIXED_ENVIRONMENT) - set(env)) == sorted(dropped)
    assert env == {k: v for k, v in FIXED_ENVIRONMENT.items() if k not in dropped}


REPO = Path(__file__).resolve().parent.parent
CORE_SOURCE = REPO / "nova_core" / "src"
# The one call allowed a name that is not a literal: a plugin's ctx.secret, which reads only a name
# that plugin's manifest lists (and child_env drops every manifest's secrets).
PASS_THROUGH = {("speakrail/plugins/runtime.py", "secret")}
# The names core imports config_moves under (config.py: `from . import config_moves as _moves`).
CONFIG_MOVES_ALIASES = {"_moves", "config_moves"}


def _named(arg):
    """the secret name an argument fixes: a string literal, or a text constant of config_moves
    under a name that is config_moves (`_moves.FRONTIER_KEY`: the one file that may name a
    plugin's secret); None for anything else"""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if (
        isinstance(arg, ast.Attribute)
        and isinstance(arg.value, ast.Name)
        and arg.value.id in CONFIG_MOVES_ALIASES
    ):
        value = getattr(config_moves, arg.attr, None) if arg.attr.isupper() else None
        return value if isinstance(value, str) else None
    return None


def secret_reads(root):
    """(file below root, enclosing function, the name or None if not a literal) of every
    `secret(...)` or `<x>.secret(...)` call in the Python files under root. It does not see
    `secret` imported under another name, `config._secrets()` or a direct `os.environ` read (only
    config.py reads os.environ, by the project's rule, not by this walk)"""
    found = []
    for file in sorted(root.rglob("*.py")):
        where = file.relative_to(root).as_posix()

        def visit(node, function, where=where):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if isinstance(node, ast.Call):
                callee = node.func
                name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
                if name == "secret":
                    arg = node.args[0] if len(node.args) == 1 and not node.keywords else None
                    found.append((where, function, _named(arg)))
            for child in ast.iter_child_nodes(node):
                visit(child, function)

        visit(ast.parse(file.read_text(encoding="utf-8")), "")
    return found


def unknown_secret_reads(root, known):
    """what a source walk refuses: a literal name in no list, or a name that is not a literal
    outside PASS_THROUGH (so no read can hide behind a variable)"""
    problems = []
    for where, function, name in secret_reads(root):
        if name is None and (where, function) not in PASS_THROUGH:
            problems.append(f"{where} in {function or 'the module'}: a name that is not a literal")
        elif name is not None and name not in known:
            problems.append(f"{where}: {name} is in neither CORE_SECRETS nor a manifest")
    return problems


def known_secrets():
    return set(config.CORE_SECRETS) | plugins.declared_secrets([REPO / "plugins"])


def test_every_secret_core_reads_is_a_core_secret_or_a_manifest_secret():
    assert unknown_secret_reads(CORE_SOURCE, known_secrets()) == []


def test_every_core_secret_is_read_by_core():
    names = {name for _, _, name in secret_reads(CORE_SOURCE) if name is not None}
    assert sorted(set(config.CORE_SECRETS) - names) == []


def test_the_source_walk_refuses_a_new_name_and_a_hidden_one(tmp_path):
    (tmp_path / "speakrail").mkdir()
    (tmp_path / "speakrail" / "new.py").write_text(
        "from .config import secret\n"
        "KEY = secret('NEW_KEY')\n"
        "def read(name):\n"
        "    return secret(name)\n"
        "OK = config.secret('SERPER_API_KEY')\n"
        "MOVED = secret(_moves.FRONTIER_KEY)\n"
        "def other(x):\n"
        "    return secret(x.KEY_NAME)\n"
        "def lookalike(x):\n"
        "    return secret(x.FRONTIER_KEY)\n",
        encoding="utf-8",
    )
    assert unknown_secret_reads(tmp_path, known_secrets()) == [
        "speakrail/new.py: NEW_KEY is in neither CORE_SECRETS nor a manifest",
        "speakrail/new.py in read: a name that is not a literal",
        "speakrail/new.py in other: a name that is not a literal",
        "speakrail/new.py in lookalike: a name that is not a literal",
    ]


def test_the_callers_drops_are_absent(folder, monkeypatch):
    for name in ("AGENT_ONE", "AGENT_TWO", "OTHER"):
        monkeypatch.setenv(name, "x")
    env = config.child_env(drop_prefixes=("AGENT_",), drop_keys=("OTHER",))
    assert "AGENT_ONE" not in env and "AGENT_TWO" not in env and "OTHER" not in env


def test_set_vars_win_even_over_a_drop(folder, monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "old")
    monkeypatch.setenv("AGENT_ONE", "old")
    env = config.child_env(drop_prefixes=("AGENT_",), AGENT_ONE="new", DEMO_KEY="given")
    assert env["AGENT_ONE"] == "new" and env["DEMO_KEY"] == "given"


def test_the_parent_environment_is_untouched(folder, monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "x")
    before = dict(os.environ)
    env = config.child_env(drop_keys=("PATH",), EXTRA="1")
    env["MORE"] = "1"
    assert dict(os.environ) == before


def test_a_manifest_that_cannot_be_read_does_not_raise(folder, monkeypatch):
    (folder / "demo" / "plugin.toml").write_text("not = [toml", encoding="utf-8")
    (folder / "empty").mkdir()
    (folder / "empty" / "plugin.toml").write_bytes(b"\xff\xfe")
    monkeypatch.setenv("KEEP_ME", "x")
    assert config.child_env()["KEEP_ME"] == "x"


def test_plugin_api_exports_the_same_function(folder, monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "x")
    assert "DEMO_KEY" not in plugin_api.child_env()
    assert plugin_api.child_env(A="1")["A"] == "1"


@pytest.mark.parametrize(
    "name",
    ["PATH", "HOME", "USER", "SHELL", "LANG", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV", "LC_ALL"]
    + ["XDG_RUNTIME_DIR", "NOVA_HOME", "SPEAKRAIL_HOME", "lower_case", "1BAD", "HAS-DASH", ""],
)
def test_a_manifest_may_not_name_a_system_variable_as_a_secret(tmp_path, name):
    root = tmp_path / "plugins"
    make(root, "demo", secrets=f'["{name}"]')
    manifests, statuses = plugins.discover([root])
    assert "demo" not in manifests
    assert statuses[0].state == "skipped"
    assert "secret" in statuses[0].reason and "demo" in statuses[0].reason


def test_an_ordinary_secret_name_is_accepted(tmp_path):
    root = tmp_path / "plugins"
    make(root, "demo", secrets='["HA_TOKEN", "ICLOUD_APP_PASSWORD", "A1_B"]')
    manifests, _ = plugins.discover([root])
    assert manifests["demo"].secrets == ("HA_TOKEN", "ICLOUD_APP_PASSWORD", "A1_B")


FAKE_ENVIRONMENT = {
    "PATH": "/usr/bin",
    "HOME": "/home/fake",
    "LANG": "C",
    "ANTHROPIC_API_KEY": "k",
    "HERMES_SESSION_ID": "1",
    "HERMES_UI_X": "1",
    "HERMES_RPC_Y": "1",
    "HERMES_CRON_Z": "1",
    "HERMES_KERNEL": "1",
    "HERMES_DELEGATED": "1",
    "_HERMES_X": "1",
    "AI_AGENT": "1",
    "HERMES_AGENT": "1",
    "HOME_ADDRESS": "x",
    "HOME_LAT": "1",
    "HOME_LON": "1",
    "HA_URL": "x",
    "HA_ALLOW": "x",
    "SPEAKRAIL_REMINDERS": "x",
    "NOVA_PLUGIN_HOME_ASSISTANT_URL": "x",
    "SPEAKRAIL_MEMORY_MODEL": "m",
}


def _old_scrubbed_env(environ, drop_prefixes=(), drop_keys=(), **set_vars):
    """the function as it was before this change, kept here to compare against"""
    prefixes = tuple(drop_prefixes)
    env = {
        k: v
        for k, v in environ.items()
        if not (prefixes and k.startswith(prefixes)) and k not in drop_keys
    }
    env.update(set_vars)
    return env


def test_scrubbed_env_differs_from_the_old_one_only_by_the_new_drops(monkeypatch, tmp_path, cfg):
    cfg(plugin_dirs=str(tmp_path / "none"))
    monkeypatch.setattr(os, "environ", dict(FAKE_ENVIRONMENT))
    old = _old_scrubbed_env(FAKE_ENVIRONMENT, HERMES_ENV_DROP, HERMES_ENV_DROP_KEYS, X="1")
    new = config.child_env(drop_prefixes=HERMES_ENV_DROP, drop_keys=HERMES_ENV_DROP_KEYS, X="1")
    assert set(old) - set(new) == {
        "HA_URL",
        "HA_ALLOW",
        "SPEAKRAIL_REMINDERS",
        "SPEAKRAIL_MEMORY_MODEL",
        "NOVA_PLUGIN_HOME_ASSISTANT_URL",
        # Dropped before by HERMES_ENV_DROP_KEYS; now by child_env, as moved variables.
        "HOME_ADDRESS",
        "HOME_LAT",
        "HOME_LON",
    }
    assert set(new) <= set(old)
    assert all(new[k] == old[k] for k in new)

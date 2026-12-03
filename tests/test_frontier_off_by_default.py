"""ask_frontier is off until something answers it: the shipped fireworks plugin (its table and its
key), or the hermes plugin with `frontier = true`. The key alone gives one start-up line naming
the key and the table, never the key's value; `--frontier` is accepted, ignored and named in the
moved-settings line. The old SPEAKRAIL_FRONTIER (any value) alone turns on nothing and is named
with both plugins that answer now. Neither hosted model ever stands in for the other."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import FakeHttp, Live, client_sessions, no_sockets, server_args  # noqa: E402
from speakrail import plugins  # noqa: E402
from speakrail.harness import async_results, drawer, handoffs, server  # noqa: E402
from speakrail.harness import session as MS  # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES  # noqa: E402

SHIPPED = Path(__file__).resolve().parents[1] / "plugins"
KEY = "fw-test-marker-31aa"  # stands in for FIREWORKS_API_KEY; not shaped like a real key
FACT = "For hard questions you can ask a bigger, smarter model."
# The old variables of the Hermes frontier, with the setting each names now.
NOW_EITHER = "[plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true"
OLD_HERMES = {
    "SPEAKRAIL_FRONTIER": NOW_EITHER,
    "SPEAKRAIL_FRONTIER_TOOLSETS": "[plugins.hermes] frontier_toolsets",
}
TOOLSETS_MARKER = "web,toolsets-marker-6d"  # a value that must never be echoed


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(
        home=str(tmp_path / "home"),
        plugin_data_dir=str(tmp_path / "data"),
        plugin_dirs=str(SHIPPED),
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(handoffs, "_registry", None)
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    sockets = no_sockets(monkeypatch)
    http = client_sessions(monkeypatch, FakeHttp({}))
    plugins.activate(plugins.Registry())
    yield SimpleNamespace(tmp=tmp_path, http=http)
    plugins.activate(plugins.Registry())
    assert sockets == []


def load(tables):
    """the shipped plugins with these tables, as the server loads them at start-up (active)"""
    registry = plugins.load(
        [SHIPPED], tables, reserved_tools=CORE_TOOL_NAMES, context=plugins.app_context
    )
    plugins.activate(registry)
    return registry


def page_session(env, monkeypatch):
    """(declared names, system prompt, ask_frontier runner) of a page session as the server makes
    it (no access key presented); the session is closed in a finally"""
    server_args(monkeypatch)
    mcfg = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))

    async def go():
        lv = Live(env.tmp / "session", frontier=mcfg.frontier)
        try:
            names = [t["function"]["name"] for t in lv.s.decls]
            return names, lv.s.system, lv.s.handoff_runners.get("ask_frontier")
        finally:
            await lv.s.close()

    return asyncio.run(go())


def key_lines(monkeypatch, *argv):
    server_args(monkeypatch, *argv)
    return [line for line in server.startup_notices() if "FIREWORKS_API_KEY" in line]


def test_the_key_alone_gives_no_ask_frontier_and_one_start_up_line_naming_it(env, monkeypatch):
    names, system, runner = page_session(env, monkeypatch)
    assert "ask_frontier" not in names and FACT not in system and runner is None
    lines = key_lines(monkeypatch)
    assert lines == [
        "[config] FIREWORKS_API_KEY is set, but ask_frontier is off until the fireworks plugin "
        "is enabled: add [plugins.fireworks] with enabled = true to nova.toml"
    ]
    assert KEY not in "\n".join(server.startup_notices())
    assert env.http.requests == []


def test_with_its_table_and_the_key_fireworks_answers_ask_frontier(env, monkeypatch):
    registry = load({"fireworks": {"enabled": True}})
    names, system, runner = page_session(env, monkeypatch)
    assert "ask_frontier" in names and FACT in system
    assert runner is registry.built_slots["frontier"]
    assert key_lines(monkeypatch) == []


def test_with_its_table_and_no_key_the_plugin_is_skipped_and_nothing_is_said_of_the_key(
    env, monkeypatch
):
    monkeypatch.delenv("FIREWORKS_API_KEY")
    registry = load({"fireworks": {"enabled": True}})
    (status,) = [s for s in registry.statuses if s.name == "fireworks"]
    assert (status.state, status.reason) == ("skipped", "the secret FIREWORKS_API_KEY is not set")
    names, _, runner = page_session(env, monkeypatch)
    assert "ask_frontier" not in names and runner is None
    assert key_lines(monkeypatch) == []


def test_the_frontier_switch_is_accepted_ignored_and_named(env, monkeypatch):
    args = server_args(monkeypatch, "--frontier")
    assert args.frontier is True
    (line,) = [line for line in server.startup_notices() if "--frontier" in line]
    assert (
        "--frontier (now [plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true)"
        in line
    )
    names, _, runner = page_session(env, monkeypatch)
    assert "ask_frontier" not in names and runner is None
    load({"fireworks": {"enabled": True}})
    server_args(monkeypatch, "--frontier")
    assert [line for line in server.startup_notices() if "--frontier" in line] == []


def hermes_table(env, **settings):
    """the hermes plugin's table with its frontier on, `command` a stand-in that is never run"""
    stand_in = env.tmp / "bin" / "hermes"
    stand_in.parent.mkdir(exist_ok=True)
    stand_in.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stand_in.chmod(0o755)
    return {"enabled": True, "frontier": True, "command": str(stand_in), **settings}


def moved_lines(monkeypatch, *argv):
    server_args(monkeypatch, *argv)
    return [line for line in server.startup_notices() if "no longer read" in line]


def test_the_old_hermes_variable_alone_gives_no_ask_frontier_and_names_its_replacement(
    env, monkeypatch
):
    monkeypatch.delenv("FIREWORKS_API_KEY")
    monkeypatch.setenv("SPEAKRAIL_FRONTIER", "hermes")
    names, system, runner = page_session(env, monkeypatch)
    assert "ask_frontier" not in names and FACT not in system and runner is None
    notices = (server_args(monkeypatch), server.startup_notices())[1]
    (line,) = notices
    assert f"SPEAKRAIL_FRONTIER (now {NOW_EITHER})" in line
    assert "FIREWORKS_API_KEY" not in line


@pytest.mark.parametrize("value", ["hermes", "fireworks", "Hermes"])
def test_the_old_frontier_variable_names_both_plugins_that_answer_now_whatever_its_value(
    env, monkeypatch, value
):
    """its value chose a hosted model: the line names both tables, so whoever set
    `fireworks` is not pointed at a different provider"""
    monkeypatch.delenv("FIREWORKS_API_KEY")
    monkeypatch.setenv("SPEAKRAIL_FRONTIER", value)
    (line,) = moved_lines(monkeypatch)
    assert f"SPEAKRAIL_FRONTIER (now {NOW_EITHER})" in line


@pytest.mark.parametrize("name", list(OLD_HERMES))
def test_each_old_hermes_frontier_variable_is_named_with_its_setting_and_never_its_value(
    env, monkeypatch, name
):
    monkeypatch.delenv("FIREWORKS_API_KEY")
    monkeypatch.setenv(name, TOOLSETS_MARKER)
    (line,) = moved_lines(monkeypatch)
    assert f"{name} (now {OLD_HERMES[name]})" in line
    assert TOOLSETS_MARKER not in "\n".join(server.startup_notices())


def test_the_old_hermes_variable_with_the_key_never_falls_to_fireworks_and_says_both(
    env, monkeypatch
):
    """the key is set (the fixture) and nothing fills the slot: no ask_frontier; one line names the
    old variable, the other the key, and neither repeats the other"""
    monkeypatch.setenv("SPEAKRAIL_FRONTIER", "hermes")
    names, _, runner = page_session(env, monkeypatch)
    assert "ask_frontier" not in names and runner is None
    server_args(monkeypatch)
    moved, key = server.startup_notices()
    assert f"SPEAKRAIL_FRONTIER (now {NOW_EITHER})" in moved
    assert "FIREWORKS_API_KEY" not in moved
    assert key == (
        "[config] FIREWORKS_API_KEY is set, but ask_frontier is off until the fireworks plugin "
        "is enabled: add [plugins.fireworks] with enabled = true to nova.toml"
    )
    assert "SPEAKRAIL_FRONTIER" not in key and KEY not in moved + key
    assert env.http.requests == []


def test_with_frontier_true_hermes_answers_ask_frontier_and_the_key_is_not_named(env, monkeypatch):
    registry = load({"hermes": hermes_table(env)})
    names, system, runner = page_session(env, monkeypatch)
    assert "ask_frontier" in names and FACT in system
    assert runner is registry.built_slots["frontier"] and runner.limit_s == 600
    assert key_lines(monkeypatch) == []  # something answers: the key is not what is missing
    assert moved_lines(monkeypatch) == []
    assert env.http.requests == []


def test_with_frontier_off_the_hermes_plugin_stays_on_and_leaves_the_slot_free(env, monkeypatch):
    registry = load({"hermes": hermes_table(env, frontier=False)})
    (status,) = [s for s in registry.statuses if s.name == "hermes"]
    assert (status.state, status.note) == ("on", "")
    assert registry.built_slots.get("frontier") is None
    names, _, runner = page_session(env, monkeypatch)
    assert "ask_frontier" not in names and runner is None


@pytest.mark.parametrize("first", ["fireworks", "hermes"])
def test_with_both_on_the_first_table_keeps_the_slot_and_the_other_stays_on(
    env, monkeypatch, first
):
    tables = {"fireworks": {"enabled": True}, "hermes": hermes_table(env)}
    other = "hermes" if first == "fireworks" else "fireworks"
    registry = load({first: tables[first], other: tables[other]})
    assert registry.owner_of_slot("frontier") == first
    states = {s.name: (s.state, s.note) for s in registry.statuses}
    # one note: the slot's name and the plugin's, no value
    assert states[other] == ("on", f"slot 'frontier' is already provided by plugin '{first}'")
    assert states[first] == ("on", "")
    _, _, runner = page_session(env, monkeypatch)
    assert runner is registry.built_slots["frontier"]
    # the object that answers is the first plugin's, not only the label
    assert type(runner.ask.__self__).__module__.startswith(f"nova_plugins.{first}.")


@pytest.mark.parametrize("filled", [True, False])
def test_an_api_session_gets_ask_frontier_only_with_the_default_tools_and_a_provider(
    env, monkeypatch, filled
):
    if filled:
        load({"fireworks": {"enabled": True}})
    server_args(monkeypatch)
    built = []
    monkeypatch.setattr(
        MS, "MicroSession", lambda cfg, hub, send, log_dir=None, mcfg=None: built.append(mcfg)
    )
    for default_tools in (True, False):
        server.make_live_session(lambda *_: None, default_tools=default_tools)
    assert [m.frontier for m in built] == [filled, False]

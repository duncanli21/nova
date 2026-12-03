"""The hand-off since core's old path went (Task 10): only a plugin's agent answers it, the old
variables and switch do nothing and the start-up notice names what replaced each, and with two
agents enabled the first table keeps the slot."""

import asyncio
import os
from pathlib import Path

import pytest
from speakrail import config, plugin_api, plugins
from speakrail.harness.core_tools import CORE_TOOL_NAMES
from speakrail.plugin_api import slots
from speakrail.plugin_api.testing import FakeAgent, FakeContext

SHIPPED = Path(__file__).resolve().parents[1] / "plugins"
HANDOFF_NOW = "[plugins.claude_code] enabled = true, or [plugins.hermes] agent = true"
# old variable -> what the notice says replaced it
REPLACED = {
    "SPEAKRAIL_CLAUDE": HANDOFF_NOW,
    "SPEAKRAIL_DELEGATE": "the plugin that answers the hand-off: " + HANDOFF_NOW,
    "SPEAKRAIL_HERMES_TOOLSETS": "[plugins.hermes] agent_toolsets",
    "SPEAKRAIL_HERMES_BUDGET_S": "[plugins.hermes] agent_budget_s",
    # core's `hermes_model` was ask_frontier's model; on main before the move it also pinned the
    # hand-off's, which is `agent_model` now
    "SPEAKRAIL_HERMES_MODEL": (
        "[plugins.hermes] frontier_model for ask_frontier, "
        "and [plugins.hermes] agent_model for the hand-off"
    ),
    "SPEAKRAIL_HERMES_PROVIDER": "[plugins.hermes] provider",
}
VALUE = "old-value-marker"


@pytest.fixture
def both(tmp_path, monkeypatch, cfg):
    """stand-in `claude` and `hermes` on PATH (never run), plugin data under the test's folder"""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("claude", "hermes"):
        (folder / name).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    cfg(plugin_data_dir=str(tmp_path / "data"))

    def load(entries):
        return plugins.load(
            [SHIPPED], entries, reserved_tools=CORE_TOOL_NAMES, context=plugins.app_context
        )

    return load


@pytest.mark.parametrize(
    "first,second", [("claude_code", "hermes"), ("hermes", "claude_code")], ids=["claude", "hermes"]
)
def test_with_two_agents_the_first_table_keeps_the_slot_and_the_second_stays_on(
    both, first, second
):
    tables = {"claude_code": {"enabled": True}, "hermes": {"enabled": True, "agent": True}}
    registry = both({first: tables[first], second: tables[second]})
    assert registry.owner_of_slot("agent") == first
    assert registry.owner_of_slot("helper") == "hermes"  # the hermes plugin keeps its helper
    states = {s.name: (s.state, s.note) for s in registry.statuses}
    note = f"slot 'agent' is already provided by plugin '{first}'"
    assert states[second] == ("on", note)  # one note: the slot's name and the plugin's, no value
    assert states[first] == ("on", "")
    # the object that answers is the first plugin's, not only the label
    answering = registry.built_slots["agent"].run.__self__
    assert type(answering).__module__.startswith(f"nova_plugins.{first}.")


# the accepted agent_budget_s: limit_s is twice it, and the agent slot takes 1 to 3600 seconds
BUDGET_RANGE = "agent_budget_s must be a number from 0.5 to 1800"


@pytest.mark.parametrize("budget", [float("nan"), float("inf"), 0.0, 0.49, 1800.5, -1.0], ids=str)
def test_a_bad_agent_budget_leaves_the_agent_slot_empty_and_keeps_the_helper(both, budget, caplog):
    with caplog.at_level("WARNING"):
        registry = both({"hermes": {"enabled": True, "agent": True, "agent_budget_s": budget}})
    (status,) = [s for s in registry.statuses if s.name == "hermes"]
    assert (status.state, status.note) == ("on", "")
    assert registry.owner_of_slot("agent") is None and "agent" not in registry.built_slots
    assert registry.owner_of_slot("helper") == "hermes"
    said = [r.getMessage() for r in caplog.records if r.name == "nova_plugins.hermes"]
    assert said == [f"{BUDGET_RANGE}; the hand-off is left off"]
    assert str(budget) not in said[0]


@pytest.mark.parametrize("budget", [0.5, 1800.0])
def test_the_ends_of_the_agent_budget_range_fill_the_agent_slot(both, budget, caplog):
    with caplog.at_level("WARNING"):
        registry = both({"hermes": {"enabled": True, "agent": True, "agent_budget_s": budget}})
    assert registry.owner_of_slot("agent") == "hermes"
    assert registry.built_slots["agent"].limit_s == 2 * budget
    said = [r.getMessage() for r in caplog.records if r.name == "nova_plugins.hermes"]
    # the stand-in `hermes` is a shell script that names neither, so nothing stops a cancelled
    # turn (stop.py)
    assert said == [
        "the `command` file names no Python and no Hermes install folder: a cancelled hand-off's "
        "Hermes turn is not stopped; set `helper_python` and `hermes_root` to stop it"
    ]


@pytest.mark.parametrize("name", list(REPLACED))
def test_each_moved_variable_is_named_with_the_setting_that_replaced_it(name, tmp_path):
    line = config.moved_variables_notice({name: VALUE}, str(tmp_path))
    assert f"{name} (now {REPLACED[name]})" in line
    assert VALUE not in line


def test_the_old_hermes_hand_off_variables_give_no_hand_off_without_the_plugins_agent(
    both, tmp_path
):
    """no silent change of hosted provider: the old switch and delegate = hermes no longer reach
    a setting, and the hermes plugin without agent = true fills no agent slot"""
    old = {"SPEAKRAIL_CLAUDE": "1", "SPEAKRAIL_DELEGATE": "hermes"}
    loaded = config.load(env={"NOVA_HOME": str(tmp_path), **old})
    assert not {"claude", "delegate"} & set(vars(loaded))
    registry = both({"hermes": {"enabled": True}})
    assert registry.owner_of_slot("agent") is None
    assert registry.owner_of_slot("helper") == "hermes"
    line = config.moved_variables_notice(old, str(tmp_path))
    assert all(f"{name} (now " in line for name in old)


@pytest.mark.parametrize(
    "key",
    [
        "claude",
        "delegate",
        "hermes_toolsets",
        "hermes_budget_s",
        "hermes_model",
        "hermes_provider",
        "frontier",
        "frontier_toolsets",
    ],
)
def test_an_old_key_in_the_json_config_is_named_and_not_refused(key, tmp_path):
    base = tmp_path / "base.json"
    base.write_text(f'{{"{key}": "{VALUE}"}}', encoding="utf-8")
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)}
    config.load(env=env)
    line = config.moved_variables_notice(env, str(tmp_path))
    assert f"{key} in the config file (now " in line and VALUE not in line


def test_agent_job_defaults_are_an_answer_job():
    """core's hand-off jobs keep the defaults: an answer, the provider's own model, folder and
    limit"""
    (job,) = FakeContext().agent_jobs("check the disk")
    assert (job.purpose, job.tier, job.workdir, job.limit_s) == ("answer", "default", "", 0.0)
    assert plugin_api.AGENT_PURPOSES == ("answer", "code")
    assert plugin_api.AGENT_TIERS == ("default", "strong")


AGENT_PLUGIN = """
from speakrail.plugin_api import Plugin
from speakrail.plugin_api.testing import FakeAgent

plugin = Plugin()


class Agent(FakeAgent):
    {body}


@plugin.provides("agent")
def agent(ctx):
    made = Agent()
    {purposes}
    return made
"""
MANIFEST = """name = "demo"
description = "A demo."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []
"""


def load_agent(root: Path, purposes: str = "", body: str = ""):
    """the plugin `demo` providing a FakeAgent; `purposes`, a line run on the agent made, `body`,
    one in its class"""
    folder = root / "demo"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST, encoding="utf-8")
    code = AGENT_PLUGIN.format(purposes=purposes or "pass", body=body or "pass")
    (folder / "plugin.py").write_text(code, encoding="utf-8")
    return plugins.load(
        [root],
        {"demo": {"enabled": True}},
        overrides={},
        reserved_tools=CORE_TOOL_NAMES,
        context=lambda loaded: FakeContext(name=loaded.manifest.name, config=loaded.config),
    )


def test_provider_purposes_default_to_answer(tmp_path):
    assert slots.PURPOSES_ATTRIBUTE == "purposes"
    registry = load_agent(tmp_path / "none", "del made.purposes")
    assert registry.built_slots["agent"].purposes == ("answer",)
    registry = load_agent(tmp_path / "both", "made.purposes = ('code', 'answer')")
    assert registry.built_slots["agent"].purposes == ("code", "answer")


MARK = "zz_marked_value"
BAD_PURPOSES = [
    "made.purposes = ['answer']",
    "made.purposes = ('code',)",
    "made.purposes = ()",
    "made.purposes = ('answer', 'answer')",
    f"made.purposes = ('answer', {MARK!r})",
    "made.purposes = 'answer'",
    "made.purposes = None",
    "made.purposes = ('answer', type('S', (str,), {})('code'))",
]


@pytest.mark.parametrize("line", BAD_PURPOSES)
def test_provider_with_bad_purposes_refused_naming_the_attribute(tmp_path, line):
    registry = load_agent(tmp_path, line)
    assert "agent" not in registry.built_slots
    (status,) = [s for s in registry.statuses if s.name == "demo"]
    reason = (
        "provider of slot 'agent': its purposes must be a tuple of distinct values of "
        'AGENT_PURPOSES, "answer" among them'
    )
    assert (status.state, status.reason) == ("skipped", reason)


def test_provider_whose_purposes_raise_is_refused_by_the_type_only(tmp_path):
    body = f"purposes = property(lambda self: 1 / 0, lambda self, value: None)  # {MARK}"
    registry = load_agent(tmp_path, body=body)
    assert "agent" not in registry.built_slots
    (status,) = [s for s in registry.statuses if s.name == "demo"]
    reason = "provider of slot 'agent': reading its purposes raised ZeroDivisionError"
    assert (status.state, status.reason) == ("skipped", reason)


def test_fake_agent_satisfies_the_slot():
    agent = FakeAgent(purposes=("answer", "code"), result={"error": "failed"}, limit_s=5.0)
    kept, reason = slots.read("agent", agent)
    assert reason == ""
    assert slots.problem("agent", kept, reserved=CORE_TOOL_NAMES, fact_max=300) is None
    assert (kept.tool, kept.limit_s, kept.purposes) == ("fake_agent", 5.0, ("answer", "code"))
    assert all(callable(getattr(agent, m)) for m in slots.methods("agent"))
    (job,) = FakeContext().agent_jobs("check the disk")
    assert asyncio.run(agent.run(job)) == {"error": "failed"}
    assert agent.jobs == [job]
    plain = FakeAgent()
    assert (plain.purposes, plain.limit_s) == (("answer",), 60.0)
    assert asyncio.run(plain.run(job)) == {"answer": "done"}
    assert plain.forget("key") is None

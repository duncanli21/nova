"""The text the model sees is pinned byte for byte: the tool block and the system prompt, with
no plugin enabled and with three configured homes ("house", "full").

Each is built in a child process from a clean environment and a temp home, so neither the
developer's settings nor the order in which tests import speakrail can change it. The child
records every network or subprocess attempt (session code swallows exceptions, so raising alone
would hide one); every test asserts the record is empty.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
# The last line of the system prompt is the date; it is the only part that changes between runs.
DATE_LINE_PREFIX = "Current date and time: "
# The clock the child sees (a Friday, 12:00 UTC): digests and the continuity fact print their age.
FROZEN_NOW = 1795176000.0

# Invented values: enough for the calendar plugin to count as set up; nothing here is contacted.
CALENDAR_ENV = {
    "NOVA_PLUGIN_CALENDAR_ENABLED": "true",
    "NOVA_PLUGIN_CALENDAR_USER": "u",
    "NOVA_PLUGIN_CALENDAR_CALENDARS": '["A"]',
    "ICLOUD_APP_PASSWORD": "pw",
}

HOUSE_TOML = """\
[plugins.calendar]
enabled = true
user = "house@example.invalid"
calendars = ["Family", "Chores"]
"""
HOME_ASSISTANT_TOML = """\

[plugins.home_assistant]
enabled = true
# ha.invalid is a reserved test domain: nothing may contact it.
url = "http://ha.invalid:8123"
"""
HOUSE_ENV = {
    "HA_TOKEN": "invented-ha-token",
    "ICLOUD_APP_PASSWORD": "invented-secret",
}

GARDEN_TOML = """\
name = "garden"
description = "A test plugin: one prompt fact and one tool."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
"""
GARDEN_PY = """\
from speakrail.plugin_api import Plugin, ToolContext

plugin = Plugin()

WATER = {"description": "Water the garden.", "args": {"bed?": "string"}}


@plugin.tool("water_garden", WATER)
async def water_garden(ctx: ToolContext, bed: str = "") -> dict:
    return {"watered": str(bed)}


@plugin.prompt_fact
def garden_fact(ctx) -> str:
    return "The garden has a pond."
"""

MEMORY_TOML = """
[plugins.memory]
enabled = true
"""

# After memory's: core declared the timers and the system check after the memory tools.
TIMERS_TOML = """
[plugins.timers]
enabled = true

[plugins.system_check]
enabled = true
"""

# After the system check's: core declared get_around after the timers and the system check.
PLACES_TOML = """
[plugins.places]
enabled = true
"""

# Run in the child after the plugins started and before the session is built: the memory
# plugin's stores are written through its own functions, with the clock frozen at FROZEN_NOW.
# `plugin(name)` is a loaded plugin's module, `ctx` its app context.
FULL_SETUP = """
service = plugin("plugin")._service(ctx)
facts, continuity = plugin("facts"), plugin("continuity")
facts.add_fact(service.store, "The user's cat is called Biscuit.")
facts.add_fact(service.store, "Bin day is Tuesday.")
service.store.add_digest("s1", "", "garden", "buy seeds", "Talked about the garden.", 3,
                         created=FROZEN_NOW - 3 * 3600)
continuity.save(["User: what is on tonight?", "Assistant: Nothing yet."], service.tail_path,
                service.log, now=FROZEN_NOW - 300)
"""

# The hand-off: the claude_code plugin, for a session with the access key. Loading it needs a
# `claude` on PATH: a stand-in that is never run (the child refuses every process start).
# Web search is a plugin's: on in every profile, as core's own was before the move.
WEB_SEARCH_TOML = "[plugins.web_search]\nenabled = true\n"
CLAUDE_CODE_TOML = "\n[plugins.claude_code]\nenabled = true\n"
# Self-improvement, a plugin since plan 3c-c M6: on in the house, full and calendar rows, whose
# pinned lists kept its tools; off by default, so the default row lost them.
SELF_IMPROVE_TOML = "\n[plugins.self_improve]\nenabled = true\n"
# ask_frontier: the fireworks plugin, with an invented key (nothing is ever sent).
FIREWORKS_TOML = "\n[plugins.fireworks]\nenabled = true\n"
FIREWORKS_ENV = {"FIREWORKS_API_KEY": "fw-golden-invented"}

# Every profile in one table. toml: <home>/nova.toml. env: the environment. files: written under
# the home. setup: code run in the child before the session. mcfg: MicroCfg fields.
# summary: also build the prompt with this conversation summary set (it hides the continuity fact).
# search (optional): the session's search switch, "on" when not given. Every profile enables the
# web_search plugin (WEB_SEARCH_TOML, first in nova.toml), as main's sessions searched.
# Moving an ability into a plugin changes the "house" and "full" rows only: the plugin's table is
# the last, because core appended the memory facts after every plugin's.
PROFILES = {
    "default": {"toml": "", "env": {}, "files": {}, "setup": "", "mcfg": {}, "summary": ""},
    # the default with no search backend: nothing is declared to search with, so no fact says so
    "nosearch": {
        "toml": "",
        "env": {},
        "files": {},
        "setup": "",
        "mcfg": {},
        "summary": "",
        "search": "off",
    },
    "house": {
        "toml": HOUSE_TOML
        + HOME_ASSISTANT_TOML
        + MEMORY_TOML
        + TIMERS_TOML
        + PLACES_TOML
        + SELF_IMPROVE_TOML,
        "env": HOUSE_ENV,
        "files": {},
        "setup": "",
        # the access key: self-improvement's tools are declared only with it (3c-c M11)
        "mcfg": {"trusted": True},
        "summary": "",
    },
    "full": {
        "toml": HOUSE_TOML
        + "\n[plugins.garden]\nenabled = true\n"
        + HOME_ASSISTANT_TOML
        + MEMORY_TOML
        + TIMERS_TOML
        + PLACES_TOML
        + SELF_IMPROVE_TOML
        + CLAUDE_CODE_TOML
        + FIREWORKS_TOML,
        "env": {
            **HOUSE_ENV,
            **FIREWORKS_ENV,
            "SPEAKRAIL_EXTRA_FACTS": "The house has a blue door|The kitchen faces south",
        },
        "files": {"plugins/garden/plugin.toml": GARDEN_TOML, "plugins/garden/plugin.py": GARDEN_PY},
        "setup": FULL_SETUP,
        "mcfg": {
            "trusted": True,
            "frontier": True,
            "instructions": "Always answer in one sentence.",
        },
        "summary": "We talked about seeds.",
    },
}

# Builds a session without a model server: the engine object only stores its address.
CHILD = """
import asyncio, json, os, socket, subprocess, sys, time, types

profile = json.loads(sys.argv[1])
FROZEN_NOW = profile["frozen_now"]
attempts = []


def blocked(what):
    def refuse(*args, **kwargs):
        # Plain values only: the repr of a half-built object (a Popen) would itself raise.
        plain = [a for a in args if isinstance(a, (str, bytes, int, list, tuple))]
        attempts.append([what, repr(plain[:2])])
        raise AssertionError(what + " is not allowed while building a session")
    return refuse


for name in ("connect", "connect_ex", "sendto"):
    setattr(socket.socket, name, blocked("socket." + name))
for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
    setattr(socket, name, blocked("socket." + name))
subprocess.Popen.__init__ = blocked("subprocess.Popen")
for name in ("system", "posix_spawn", "fork", "execv"):
    setattr(os, name, blocked("os." + name))
for name in ("create_subprocess_exec", "create_subprocess_shell"):
    setattr(asyncio, name, blocked("asyncio." + name))
    setattr(asyncio.subprocess, name, blocked("asyncio.subprocess." + name))


class Clock:  # the same module, with time.time() frozen
    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def time():
        return FROZEN_NOW


from speakrail.harness import protocol as P
from speakrail import plugins
from speakrail.harness import session, when
from speakrail.harness.cascade import Cfg
from speakrail.harness.core_tools import CORE_TOOL_NAMES
import datetime

session.time = Clock()
when.now = lambda: datetime.datetime.fromtimestamp(FROZEN_NOW, when.home_tz())

seen = []
start = P.Context.start
P.Context.start = lambda self, system, tools: (seen.append(tools), start(self, system, tools))[1]

plugins.start(CORE_TOOL_NAMES)  # as the server does at start-up, before any session


def plugin(module):
    # a module of the loaded memory plugin, its clock frozen like the session's
    # ("plugin" is plugin.py, which is the package itself in sys.modules)
    found = sys.modules["nova_plugins.memory" + ("" if module == "plugin" else "." + module)]
    if hasattr(found, "time"):
        found.time = Clock()
    return found


loaded = [l for l in plugins.current().loaded() if l.manifest.name == "memory"]
for part in ("plugin", "store", "continuity"):
    if loaded:
        plugin(part)
exec(profile["setup"], {"FROZEN_NOW": FROZEN_NOW, "plugin": plugin,
                        "ctx": plugins.app_context(loaded[0]) if loaded else None})


def build_text(s):
    return s._system_text().rpartition("\\n")


async def main():  # the session needs a running loop for its queues
    mc = session.MicroCfg(bias={}, **profile["mcfg"])
    s = session.MicroSession(Cfg(search=profile["search"]), object(), lambda event: None, mcfg=mc)
    head, _, date_line = build_text(s)
    summarised = ""
    if profile["summary"]:
        s.conv_summary = profile["summary"]
        summarised = build_text(s)[0]
    return head, summarised, date_line


head, summarised, date_line = asyncio.run(main())
print(json.dumps({"tools": json.dumps(seen[0]), "system": head, "system_summary": summarised,
                  "date_line": date_line, "attempts": attempts}))
"""


def fake_claude(tmp_path: Path) -> Path:
    """<tmp>/bin with a `claude` that would only fail; the folder"""
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "claude").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (folder / "claude").chmod(0o755)
    return folder


def build(tmp_path: Path, profile: str | dict = "default") -> dict:
    """{tools, system, system_summary, date_line, attempts} of a session built in a clean child."""
    spec = PROFILES[profile] if isinstance(profile, str) else profile
    nova_home = tmp_path / "nova"
    nova_home.mkdir()
    (nova_home / "nova.toml").write_text(WEB_SEARCH_TOML + spec["toml"], encoding="utf-8")
    for relative, text in spec["files"].items():
        (nova_home / relative).parent.mkdir(parents=True, exist_ok=True)
        (nova_home / relative).write_text(text, encoding="utf-8")
    search_path = os.environ.get("PATH", "")
    if CLAUDE_CODE_TOML in spec["toml"]:
        search_path = f"{fake_claude(tmp_path)}{os.pathsep}{search_path}"
    env = {
        **spec["env"],
        "HOME": str(tmp_path),
        "NOVA_HOME": str(nova_home),
        "PATH": search_path,
        "PYTHONPATH": str(ROOT / "nova_core" / "src"),
        "SPEAKRAIL_TOKENIZER_DIR": os.environ.get("SPEAKRAIL_TOKENIZER_DIR", ""),
    }
    given = json.dumps(
        {k: spec[k] for k in ("setup", "mcfg", "summary")}
        | {"frozen_now": FROZEN_NOW, "search": spec.get("search", "on")}
    )
    done = subprocess.run(
        [sys.executable, "-c", CHILD, given],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def clean(built: dict) -> dict:
    """The build, after checking that nothing tried to reach a host or start a process."""
    assert built["attempts"] == []
    assert built["date_line"].startswith(DATE_LINE_PREFIX), built["date_line"]
    return built


def pinned(name: str) -> str:
    """A golden file's text. Every golden is the text plus one final newline, compared exactly."""
    return (GOLDEN_DIR / name).read_text(encoding="utf-8")


def test_default_tool_block_is_unchanged(tmp_path):
    assert clean(build(tmp_path))["tools"] + "\n" == pinned("tools_default.json")


def test_tool_block_with_calendar_is_unchanged(tmp_path):
    # The pinned list has the memory tools, the timers, the system check and get_around, now
    # plugins: switch them on beside the calendar. Tables, not variables: plugins named only by
    # variables load in name order after every table, which would put system_check before the
    # timers and the calendar last.
    toml = (
        "[plugins.calendar]\nenabled = true\n"
        + MEMORY_TOML
        + TIMERS_TOML
        + PLACES_TOML
        + SELF_IMPROVE_TOML
    )
    # the access key, for self-improvement's tools (3c-c M11)
    mcfg = {"trusted": True}
    spec = {**PROFILES["default"], "toml": toml, "env": CALENDAR_ENV, "mcfg": mcfg}
    assert clean(build(tmp_path, spec))["tools"] + "\n" == pinned("tools_calendar.json")


def test_golden_is_the_declaration_list(tmp_path):
    declared = json.loads(clean(build(tmp_path))["tools"])
    names = [d["function"]["name"] for d in declared]
    assert names[0] == "web_search"
    assert len(names) == len(set(names))


CATALOG = ROOT / "nova_core" / "src" / "speakrail" / "harness" / "data" / "tools_catalog.json"
# Declared only when a session asks for the hand-offs: claude_code by the plugin in the agent slot,
# ask_frontier and the two task tools by core.
HAND_OFF_TOOLS = ["claude_code", "ask_frontier", "task_status", "cancel_task"]


def test_core_declares_only_upstream_tools(tmp_path):
    from speakrail.harness.core_tools import CORE_TOOL_NAMES
    from speakrail.harness.tools import RESET_TOOL

    # Upstream's tools are its training catalog's, the hand-offs aside: not the list under test.
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))["tools"]
    upstream = [name for name in catalog if name not in HAND_OFF_TOOLS]
    declared = json.loads(clean(build(tmp_path))["tools"])
    core = [*upstream, RESET_TOOL]
    assert sorted(d["function"]["name"] for d in declared) == sorted(core)
    # web_search is declared by the web_search plugin (every profile enables it), under its trained
    # name, which core no longer claims (3c-b Task 5)
    assert {*core, *HAND_OFF_TOOLS} - {"web_search"} == CORE_TOOL_NAMES


def test_the_default_system_prompt_is_pinned(tmp_path):
    assert clean(build(tmp_path))["system"] + "\n" == pinned("system_default.txt")


def test_nosearch_system_prompt_golden(tmp_path):
    """the one golden of this kind (3c-b H6): with search off, no search tool is declared, so
    the facts start at the user's city and none says the model can search the web"""
    built = clean(build(tmp_path, "nosearch"))
    assert built["system"] + "\n" == pinned("system_nosearch.txt")
    assert "Facts: 1. The user lives in " in built["system"]
    assert "search the web" not in built["system"]
    assert "web_search" not in [d["function"]["name"] for d in json.loads(built["tools"])]


def test_the_house_system_prompt_is_pinned(tmp_path):
    assert clean(build(tmp_path, "house"))["system"] + "\n" == pinned("system_house.txt")


def test_the_house_tool_block_is_pinned(tmp_path):
    assert clean(build(tmp_path, "house"))["tools"] + "\n" == pinned("tools_house.json")


OBSIDIAN_TOOLS = ["make_note", "add_to_note", "read_note", "search_notes"]


def house_with_notes(tmp_path: Path, settings: str = "write_notes = true\n") -> list[dict]:
    """The house tool block with the obsidian plugin on, over a vault made in the temp folder."""
    (tmp_path / "vault").mkdir()
    toml = f'\n[plugins.obsidian]\nenabled = true\nvault = "{tmp_path / "vault"}"\n{settings}'
    spec = {**PROFILES["house"], "toml": PROFILES["house"]["toml"] + toml}
    return json.loads(clean(build(tmp_path, spec))["tools"])


def test_obsidian_on_adds_its_four_tools_and_changes_no_other_declaration(tmp_path):
    declared = house_with_notes(tmp_path)
    names = [d["function"]["name"] for d in declared]
    assert [n for n in names if n in OBSIDIAN_TOOLS] == OBSIDIAN_TOOLS
    others = [d for d in declared if d["function"]["name"] not in OBSIDIAN_TOOLS]
    assert others == json.loads(pinned("tools_house.json"))


def test_with_obsidian_beside_home_assistant_the_tools_say_which_one_takes_what(tmp_path):
    descriptions = {
        d["function"]["name"]: d["function"]["description"] for d in house_with_notes(tmp_path)
    }
    for name in ("make_note", "add_to_note"):
        assert "reminders" in descriptions[name] and "house tools" in descriptions[name]
    # core's own record_note only lasts for the conversation: the new tool says it is the one to
    # keep a note with (record_note's own pinned description cannot change)
    assert "record_note" in descriptions["make_note"]


def test_by_default_only_the_reading_tools_are_declared(tmp_path):
    declared = house_with_notes(tmp_path, "")
    names = [d["function"]["name"] for d in declared]
    assert [n for n in names if n in OBSIDIAN_TOOLS] == ["read_note", "search_notes"]


def test_switching_reading_off_declares_only_the_writing_tools(tmp_path):
    declared = house_with_notes(tmp_path, "read_notes = false\nwrite_notes = true\n")
    names = [d["function"]["name"] for d in declared]
    assert [n for n in names if n in OBSIDIAN_TOOLS] == ["make_note", "add_to_note"]


def test_the_full_system_prompt_is_pinned(tmp_path):
    built = clean(build(tmp_path, "full"))
    assert built["system"] + "\n" == pinned("system_full.txt")
    assert built["system_summary"] + "\n" == pinned("system_full_summary.txt")


def test_the_full_tool_block_is_pinned(tmp_path):
    assert clean(build(tmp_path, "full"))["tools"] + "\n" == pinned("tools_full.json")


def test_go_away_changes_only_the_prompt_by_its_ability(tmp_path):
    spec = {**PROFILES["default"], "toml": "\n[plugins.go_away]\nenabled = true\n"}
    built = clean(build(tmp_path, spec))
    assert built["tools"] + "\n" == pinned("tools_default.json")
    golden = pinned("system_default.txt").rstrip("\n")
    assert built["system"] == golden[:-1] + "; go to sleep when told."


def test_persona_switch_adds_no_tool_and_two_facts_to_the_default_prompt(tmp_path):
    """The goldens stay as they are: on, the plugin's persona fact is the fourth numbered one,
    the abilities line after it, and everything before fact 4 is the golden's."""
    spec = {**PROFILES["default"], "toml": "\n[plugins.persona_switch]\nenabled = true\n"}
    built = clean(build(tmp_path, spec))
    assert built["tools"] + "\n" == pinned("tools_default.json")
    golden = pinned("system_default.txt").rstrip("\n")
    before_abilities = golden.split(" 4. You can:")[0]
    assert built["system"].startswith(
        before_abilities + " 4. Personas the user can switch you to by saying"
    )
    assert built["system"].count(" 4. ") == 1
    assert "; switch persona." in built["system"] and built["system"].endswith(".")


AGENT_TOML = """\
name = "agent"
description = "A test plugin: the hand-off, answered through the agent slot."
ability = "hand coding tasks to Claude Code"
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
"""
AGENT_PY = """\
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Agent:
    tool = "claude_code"
    spec = SPEC
    fact = (
        "You can ask Claude, an AI agent that works on the user's computer but thinks with a "
        "hosted model in the cloud, questions or hand it tasks."
    )
    limit_s = 900

    async def run(self, job):
        return {"answer": "done"}

    def forget(self, key):
        pass


@plugin.provides("agent")
def agent(ctx):
    return Agent()
"""


def hermes_agent(tmp_path, monkeypatch, cfg):
    """the hermes plugin's agent slot as the loader builds it with `agent = true` (a stand-in
    `hermes` on PATH that is never run)"""
    from speakrail import plugins
    from speakrail.harness.core_tools import CORE_TOOL_NAMES

    folder = tmp_path / "hermes-bin"
    folder.mkdir(parents=True)
    (folder / "hermes").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (folder / "hermes").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    cfg(plugin_data_dir=str(tmp_path / "data"))
    entry = {"hermes": {"enabled": True, "agent": True}}
    registry = plugins.load(
        [ROOT / "plugins"], entry, reserved_tools=CORE_TOOL_NAMES, context=plugins.app_context
    )
    return registry.built_slots["agent"]


HERMES_NAMES_CLAUSE = " The user may also call it Hermes, Hermes Agent or the agent."
HERMES_ABILITY = "hand tasks to Hermes Agent"


def trained_claude_code():
    pinned_tools = json.loads(pinned("tools_full.json"))
    (trained,) = [d for d in pinned_tools if d["function"]["name"] == "claude_code"]
    return trained


def test_the_hermes_agents_claude_code_spec_is_the_trained_declaration_plus_its_names(
    tmp_path, monkeypatch, cfg
):
    """the spec core's old path declared, moved into the hermes plugin with its runner, declares
    what tools_full.json pins plus one sentence that says the user may call the agent Hermes"""
    from speakrail.harness import protocol

    agent = hermes_agent(tmp_path, monkeypatch, cfg)
    trained = trained_claude_code()
    declared = protocol.tool_declaration(agent.tool, agent.spec)
    assert agent.tool == "claude_code"
    assert "Hermes" in declared["function"]["description"]
    trained_text = trained["function"]["description"]
    head, tail = trained_text.split(" Async:", 1)
    assert declared["function"]["description"] == head + HERMES_NAMES_CLAUSE + " Async:" + tail
    declared["function"]["description"] = trained_text
    assert declared == trained
    # what the declaration does not show: the trained spec's kind of tool and its domain
    assert (agent.spec["mode"], agent.spec["domain"]) == ("async", "background_ai")


def test_the_full_profile_with_the_hand_off_from_a_plugin_is_byte_identical(
    tmp_path, monkeypatch, cfg
):
    # the trained spec: the names clause is the one difference the test above pins
    spec = dict(hermes_agent(tmp_path / "spec", monkeypatch, cfg).spec)
    spec["description"] = spec["description"].replace(HERMES_NAMES_CLAUSE, "", 1)

    full = PROFILES["full"]
    mcfg = {**{k: v for k, v in full["mcfg"].items() if k != "claude"}, "trusted": True}
    code = AGENT_PY.replace("SPEC", repr(dict(spec)), 1)
    agent = {"plugins/agent/plugin.toml": AGENT_TOML, "plugins/agent/plugin.py": code}
    files = {**full["files"], **agent}
    toml = full["toml"].replace(CLAUDE_CODE_TOML, "\n[plugins.agent]\nenabled = true\n")
    built = clean(build(tmp_path, {**full, "toml": toml, "files": files, "mcfg": mcfg}))
    assert built["tools"] + "\n" == pinned("tools_full.json")
    assert built["system"] + "\n" == pinned("system_full.txt")
    assert built["system_summary"] + "\n" == pinned("system_full_summary.txt")


FRONTIER_TOML = (
    AGENT_TOML.replace('name = "agent"', 'name = "frontier"', 1)
    .replace(
        "the hand-off, answered through the agent slot",
        "ask_frontier, through the frontier slot",
        1,
    )
    .replace("hand coding tasks to Claude Code", "ask a bigger model hard questions", 1)
)
FRONTIER_PY = """\
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Frontier:
    limit_s = 600

    async def ask(self, job):
        return {"answer": "done"}


@plugin.provides("frontier")
def frontier(ctx):
    return Frontier()
"""


def test_the_full_profile_with_ask_frontier_from_a_plugin_is_byte_identical(tmp_path):
    full = PROFILES["full"]
    frontier = {
        "plugins/frontier/plugin.toml": FRONTIER_TOML,
        "plugins/frontier/plugin.py": FRONTIER_PY,
    }
    files = {**full["files"], **frontier}
    # the first table in config order would keep the slot: this provider stands in for fireworks
    toml = full["toml"].replace(FIREWORKS_TOML, "\n[plugins.frontier]\nenabled = true\n")
    built = clean(build(tmp_path, {**full, "toml": toml, "files": files}))
    assert built["tools"] + "\n" == pinned("tools_full.json")
    assert built["system"] + "\n" == pinned("system_full.txt")
    assert built["system_summary"] + "\n" == pinned("system_full_summary.txt")


def test_the_full_profile_with_ask_frontier_through_hermes_is_byte_identical(tmp_path):
    """the hermes plugin's frontier (core's old SPEAKRAIL_FRONTIER=hermes path before) in place of
    fireworks: the same prompt. `command` is a stand-in that is never run."""
    full = PROFILES["full"]
    stand_in = tmp_path / "hermes-bin" / "hermes"
    stand_in.parent.mkdir()
    stand_in.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stand_in.chmod(0o755)
    hermes = (
        "\n[plugins.hermes]\nenabled = true\nhelper = false\nfrontier = true\n"
        f'command = "{stand_in}"\n'
    )
    toml = full["toml"].replace(FIREWORKS_TOML, hermes)
    env = {k: v for k, v in full["env"].items() if k not in FIREWORKS_ENV}
    built = clean(build(tmp_path, {**full, "toml": toml, "env": env}))
    assert '"ask_frontier"' in built["tools"]
    assert built["tools"] + "\n" == pinned("tools_full.json")
    expected = pinned("system_full.txt").replace(
        "; ask a bigger model hard questions.", f"; {HERMES_ABILITY}."
    )
    expected_summary = pinned("system_full_summary.txt").replace(
        "; ask a bigger model hard questions.", f"; {HERMES_ABILITY}."
    )
    assert built["system"] + "\n" == expected
    assert built["system_summary"] + "\n" == expected_summary


def test_the_guard_records_a_request_that_the_session_swallows(tmp_path):
    swallowed = """
import socket, subprocess
for attempt in (lambda: socket.gethostbyname("ha.invalid"),
                lambda: socket.socket().connect_ex(("ha.invalid", 80)),
                lambda: subprocess.run(["true"])):
    try: attempt()
    except Exception: pass
"""
    built = build(tmp_path, {**PROFILES["default"], "setup": swallowed})
    assert [a[0] for a in built["attempts"]] == [
        "socket.gethostbyname",
        "socket.connect_ex",
        "subprocess.Popen",
    ]

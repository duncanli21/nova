"""`ToolContext.trusted` and the two declaration gates of `Plugin.tool`: `trusted` and `setting`."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import cascade
from speakrail.harness import session as ms
from speakrail.plugin_api import Plugin, PluginError
from speakrail.plugin_api.testing import FakeContext

GATED = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
RAN = []
SEEN = []
SPEC = {"description": "d", "args": {}}


@plugin.tool("open_tool", SPEC)
async def open_tool(ctx):
    RAN.append("open_tool")
    return {"trusted": ctx.trusted}


@plugin.tool("keyed_tool", SPEC, trusted=True)
async def keyed_tool(ctx):
    RAN.append("keyed_tool")
    return {"ran": True}


@plugin.tool("sorted_tool", SPEC, setting="confirm")
async def sorted_tool(ctx):
    RAN.append("sorted_tool")
    return {"ran": True}


@plugin.tool("both_tool", SPEC, trusted=True, setting="confirm")
async def both_tool(ctx):
    RAN.append("both_tool")
    return {"ran": True}


@plugin.on("session_start")
def started(ctx):
    SEEN.append(ctx.trusted)
"""

UNAVAILABLE = {"status": "unavailable"}


def write_plugin(root: Path, name: str, code: str, config: str) -> None:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)  # a test may load it again with another table
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        f"hosted_model = false\nsecrets = []\npython_requires = []\n[config]\n{config}",
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text(code, encoding="utf-8")


@pytest.fixture
def load(tmp_path):
    """load(code, config_toml, **table) loads plugin `demo` as the active registry."""

    def go(code: str, config: str = "", **table) -> plugins.Registry:
        root = tmp_path / "plugins"
        write_plugin(root, "demo", code, config)
        registry = plugins.load(
            [root],
            {"demo": {"enabled": True, **table}},
            reserved_tools=set(),
            context=plugins.app_context,
        )
        plugins.activate(registry)
        return registry

    yield go
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


def make_session(**mcfg) -> ms.MicroSession:
    s = ms.MicroSession(
        cascade.Cfg(search="searxng"), Hub(), lambda event: None, mcfg=ms.MicroCfg(bias={}, **mcfg)
    )
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    return s


def reply() -> SimpleNamespace:
    return SimpleNamespace(turn=SimpleNamespace(id=1, text=lambda: "hi"), held=False)


TOOLS = ("open_tool", "keyed_tool", "sorted_tool", "both_tool")


def in_session(**mcfg) -> tuple[list[str], dict[str, dict]]:
    """The demo tools a session declares, and what calling each by name answers."""

    async def main():
        s = make_session(**mcfg)
        try:
            names = [d["function"]["name"] for d in s.decls]
            answers = {name: await s._run_tool(reply(), name, {}) for name in TOOLS}
            return [n for n in names if n in TOOLS], answers
        finally:
            await s.close()

    return asyncio.run(main())


def ran() -> list[str]:
    return sys.modules["nova_plugins.demo"].RAN


def test_trusted_is_the_access_key(load):
    registry = load(GATED, "confirm = false\n")

    async def main(trusted: bool):
        s = make_session(trusted=trusted)
        try:
            s._plugins_started = True
            await plugins.emit_session("session_start", s.plugin_conversation)
            return await s._run_tool(reply(), "open_tool", {})
        finally:
            await s.close()

    assert asyncio.run(main(True)) == {"trusted": True}
    assert asyncio.run(main(False)) == {"trusted": False}
    assert sys.modules["nova_plugins.demo"].SEEN == [True, False]
    # A context made without a session is never trusted.
    alone = plugins.tool_context(registry.loaded()[0], http=None, utterance="", state={})
    assert alone.trusted is False
    assert FakeContext().trusted is False
    assert FakeContext(trusted=True).trusted is True


def test_trusted_tool_absent_without_the_key_and_refused_by_name(load):
    load(GATED, "confirm = true\n")

    guest_declared, guest_answers = in_session()
    guest_ran = list(ran())
    ran().clear()
    owner_declared, owner_answers = in_session(trusted=True)

    assert guest_declared == ["open_tool", "sorted_tool"]
    assert guest_answers["keyed_tool"] == UNAVAILABLE
    assert guest_answers["both_tool"] == UNAVAILABLE
    assert guest_ran == ["open_tool", "sorted_tool"]
    assert owner_declared == ["open_tool", "keyed_tool", "sorted_tool", "both_tool"]
    assert owner_answers["keyed_tool"] == {"ran": True}
    assert owner_answers["both_tool"] == {"ran": True}
    assert ran() == list(TOOLS)


def test_setting_tool_follows_its_boolean(load):
    load(GATED, "confirm = false\n")
    off_declared, off_answers = in_session(trusted=True)
    off_ran = list(ran())

    load(GATED, "confirm = false\n", confirm=True)
    on_declared, on_answers = in_session(trusted=True)

    assert off_declared == ["open_tool", "keyed_tool"]
    assert off_answers["sorted_tool"] == UNAVAILABLE
    assert off_answers["both_tool"] == UNAVAILABLE
    assert off_ran == ["open_tool", "keyed_tool"]
    assert on_declared == list(TOOLS)
    assert on_answers["sorted_tool"] == {"ran": True}


ONE_SETTING_TOOL = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.tool("sorted_tool", {"description": "d", "args": {}}, setting="confirm")
async def sorted_tool(ctx):
    return {}
"""


@pytest.mark.parametrize(
    "config",
    ["", 'confirm = "yes"\n', "confirm = 1\n", "confirm = [true]\n"],
    ids=["missing", "text", "number", "list"],
)
def test_setting_must_be_a_boolean_config_key(load, config):
    registry = load(ONE_SETTING_TOOL, config)

    (status,) = registry.statuses
    assert status.state == "skipped"
    assert status.reason == "tool 'sorted_tool': setting 'confirm' must be a boolean in [config]"
    assert registry.tool_names() == []


@pytest.mark.parametrize(
    ("gate", "message"),
    [
        ({"trusted": "yes"}, "tool 't': trusted must be True or False"),
        ({"trusted": 1}, "tool 't': trusted must be True or False"),
        ({"setting": 5}, "tool 't': setting must be the name of a [config] key"),
    ],
)
def test_gates_take_only_their_types(gate, message):
    with pytest.raises(PluginError) as raised:
        Plugin().tool("t", {"description": "d", "args": {}}, **gate)
    assert str(raised.value) == message


@pytest.mark.parametrize("gate", [{"trusted": True}, {"setting": "confirm"}])
@pytest.mark.parametrize("spec", [{"description": "d", "args": {"query": "string"}}, lambda sc: {}])
def test_lead_tool_cannot_be_gated(gate, spec):
    with pytest.raises(PluginError) as raised:
        Plugin().tool("lead_tool", spec, lead=True, **gate)
    assert str(raised.value) == (
        "tool 'lead_tool': a lead tool is declared in every session that searches, "
        "so it takes neither trusted nor setting"
    )

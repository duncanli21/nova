"""The system prompt's line of the abilities the enabled plugins give."""

import tomllib
from pathlib import Path

import pytest
from speakrail import plugins
from speakrail.plugins import facts

CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
"""

LEAD_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.tool("demo_search", {"description": "d", "args": {"query": "string"}}, lead=True)
async def demo_search(ctx, query=""):
    return {"ok": True}
"""


def write(root: Path, name: str, ability: str | None, code: str = CODE) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    line = f'ability = "{ability}"\n' if ability is not None else ""
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        f"hosted_model = false\nsecrets = []\npython_requires = []\n{line}\n[config]\n",
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text(code, encoding="utf-8")


def activate(root: Path, enabled: list[str]) -> plugins.Registry:
    # the config's order is the order given (a folder listing's depends on the file system)
    off = sorted(p.name for p in root.iterdir() if p.name not in enabled)
    registry = plugins.load(
        [root],
        {name: {"enabled": name in enabled} for name in [*enabled, *off]},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    plugins.activate(registry)
    return registry


@pytest.fixture(autouse=True)
def no_registry_afterwards():
    yield
    plugins.activate(plugins.Registry())


def test_it_lists_enabled_plugins_with_abilities_in_config_order(tmp_path):
    root = tmp_path / "plugins"
    write(root, "calendar", "read the household calendar")
    write(root, "timers", "set named countdown timers")
    write(root, "plain", None)
    activate(root, ["calendar", "timers", "plain"])

    assert (
        plugins.ability_fact(lead=False)
        == "You can: read the household calendar; set named countdown timers."
    )


def test_a_plugin_that_is_off_or_has_no_ability_is_left_out(tmp_path):
    root = tmp_path / "plugins"
    write(root, "calendar", "read the household calendar")
    write(root, "timers", "set named countdown timers")
    write(root, "empty", "")
    write(root, "plain", None)
    activate(root, ["calendar", "empty", "plain"])

    assert plugins.ability_fact(lead=False) == "You can: read the household calendar."


def test_abilities_are_kept_whole_in_config_order_up_to_the_cap(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    write(root, "first", "one two three four")
    write(root, "second", "five six seven eight")
    write(root, "third", "nine ten")
    activate(root, ["first", "second", "third"])
    monkeypatch.setattr(facts, "ABILITY_FACT_MAX_CHARS", 45)

    fact = plugins.ability_fact(lead=False)

    assert fact == "You can: one two three four."
    assert len(fact) <= facts.ABILITY_FACT_MAX_CHARS


def test_a_first_ability_that_does_not_fit_gives_no_fact(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    write(root, "long", "a" * 100)
    activate(root, ["long"])
    monkeypatch.setattr(facts, "ABILITY_FACT_MAX_CHARS", 40)

    assert plugins.ability_fact(lead=False) is None


def test_the_fact_can_be_switched_off(tmp_path, cfg):
    root = tmp_path / "plugins"
    write(root, "calendar", "read the household calendar")
    activate(root, ["calendar"])

    assert plugins.ability_fact(lead=False) == "You can: read the household calendar."

    cfg(abilities_fact=False)

    assert plugins.ability_fact(lead=False) is None


def test_a_lead_plugins_ability_is_listed_only_when_its_tool_is_declared(tmp_path):
    root = tmp_path / "plugins"
    write(root, "search", "search the web", LEAD_CODE)
    activate(root, ["search"])

    assert plugins.ability_fact(lead=False) is None
    assert plugins.ability_fact(lead=True) == "You can: search the web."


def test_every_shipped_plugin_declares_a_one_line_ability():
    """thinking_sounds and voice_moods change how Nova talks, and tailscale changes how she is
    reached, not what a user can ask for, so they are the shipped plugins allowed to declare no
    ability."""
    root = Path(__file__).resolve().parent.parent / "plugins"
    manifests = [
        tomllib.loads(path.read_text(encoding="utf-8"))
        for path in sorted(root.glob("[!_]*/plugin.toml"))
    ]
    without = {m["name"] for m in manifests if not m.get("ability", "").strip()}
    assert without == {"tailscale", "thinking_sounds", "voice_moods"}
    assert [m["name"] for m in manifests if "\n" in m.get("ability", "")] == []

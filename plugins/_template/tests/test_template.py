import asyncio
import logging
import shutil
import sys
from pathlib import Path

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import FakeContext, call_action, call_tool, load_plugin

FOLDER = Path(__file__).resolve().parent.parent


@pytest.fixture
def copy(tmp_path):
    """A copy under a real name: the loader skips folders that start with "_"."""
    target = tmp_path / "hello"
    shutil.copytree(FOLDER, target, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    manifest = target / "plugin.toml"
    manifest.write_text(manifest.read_text().replace('"_template"', '"hello"', 1))
    return target


@pytest.fixture
def load(copy):
    return lambda **config: load_plugin(copy, config=config)


@pytest.fixture
def ctx(copy):
    # The manifest's defaults, overridden by what the test passes.
    return lambda **config: FakeContext.for_plugin(copy, config=config)


def say_hello(plugin, context, **arguments):
    return asyncio.run(call_tool(plugin, "say_hello", context, **arguments))


def test_say_hello_uses_the_configured_greeting(load, ctx):
    plugin = load(greeting="Ahoy")
    result = say_hello(plugin, ctx(greeting="Ahoy"), name="Sam")
    assert result["greeting"] == "Ahoy, Sam!"


def test_the_result_tells_the_model_what_to_say_next(load, ctx):
    assert say_hello(load(), ctx(), name="Sam")["say"]


def test_say_hello_has_one_fixed_shape_per_outcome_in_key_order(load, ctx):
    """the predictable-results rule of README.md: the exact dict, key order included"""
    plugin, context = load(), ctx()
    say = ("say", "Say the greeting aloud as it is.")
    assert list(say_hello(plugin, context, name="Sam").items()) == [
        ("greeting", "Hello, Sam!"),
        say,
    ]
    assert list(say_hello(plugin, context).items()) == [("greeting", "Hello!"), say]
    assert list(say_hello(plugin, context, name="x" * 500).items()) == [
        ("error", "that name is too long"),
        ("say", "Ask the user for a shorter name."),
    ]


def test_say_hello_drops_argument_names_the_spec_no_longer_declares(load, ctx):
    result = say_hello(load(), ctx(), name="Sam", old_name="x")
    assert result["greeting"] == "Hello, Sam!"


def test_arguments_arrive_unconverted_so_the_tool_converts_them(load, ctx):
    assert say_hello(load(), ctx(), name=42)["greeting"] == "Hello, 42!"
    assert say_hello(load(), ctx())["greeting"] == "Hello!"


def test_a_name_that_is_too_long_gets_the_fixed_phrase_and_nothing_of_the_input(load, ctx):
    result = say_hello(load(), ctx(), name="x" * 500)
    assert result["error"] == "that name is too long"
    assert "xxx" not in str(result)


def test_an_empty_greeting_skips_the_plugin_with_the_check_reason(load, ctx):
    with pytest.raises(PluginError, match="greeting is empty"):
        load(greeting="  ")


def test_conversation_reset_sees_the_conversation_before_it_is_dropped(load, ctx, caplog):
    plugin, context = load(), ctx()
    say_hello(plugin, context, name="Sam")
    say_hello(plugin, context, name="Kim")
    (handler,) = plugin.events["conversation_reset"]
    with caplog.at_level(logging.INFO, logger="nova_plugins.hello"):
        handler(context)
    assert "greeted 2 people" in caplog.text
    assert context.state["greeted"] == ["Sam", "Kim"]


def panel_rows(plugin, context):
    (rows,) = [asyncio.run(fn(context)) for fn in plugin.panels.values()]
    return rows


def test_the_panel_shows_nothing_until_someone_is_greeted_then_the_newest_first(load, ctx):
    plugin, context = load(), ctx()
    assert panel_rows(plugin, context) == []
    for name in ("Sam", "Kim"):
        say_hello(plugin, context, name=name)
    rows = panel_rows(plugin, context)
    assert [row["text"] for row in rows] == ["Kim", "Sam"]
    assert all(row["actions"] == ["forget"] for row in rows)


def test_the_panel_keeps_only_the_latest_few_names(load, ctx):
    plugin, context = load(), ctx()
    module = sys.modules["nova_plugins.hello"]
    for number in range(module.RECENT_KEEP + 3):
        say_hello(plugin, context, name=f"Person {number}")
    texts = [row["text"] for row in panel_rows(plugin, context)]
    assert len(texts) == module.RECENT_KEEP
    assert texts[0] == f"Person {module.RECENT_KEEP + 2}"


def test_the_forget_action_drops_the_row_and_says_so_when_it_is_gone(load, ctx):
    plugin, context = load(), ctx()
    say_hello(plugin, context, name="Sam")
    (row,) = panel_rows(plugin, context)
    assert asyncio.run(call_action(plugin, "forget", context, row["id"])) == {"forgot": True}
    assert panel_rows(plugin, context) == []
    assert asyncio.run(call_action(plugin, "forget", context, row["id"])) == {
        "error": "no such name"
    }

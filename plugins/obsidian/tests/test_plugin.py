"""The obsidian plugin as core sees it: its four tools, the switches that declare them, what it
refuses to load with, and how its descriptions split the work with the house tools."""

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import load_plugin

from .conftest import FOLDER

SECRET_VALUE = "zz-distinct-setting-value"


def test_the_four_tools_are_registered_in_order_and_the_writes_wait():
    plugin = load_plugin(FOLDER, config={"vault": "/"})
    assert list(plugin.tools) == ["make_note", "add_to_note", "read_note", "search_notes"]
    assert [t.stateful for t in plugin.tools.values()] == [True, True, False, False]


def test_reading_and_writing_are_switched_separately():
    plugin = load_plugin(FOLDER, config={"vault": "/"})
    assert {name: t.setting for name, t in plugin.tools.items()} == {
        "make_note": "write_notes",
        "add_to_note": "write_notes",
        "read_note": "read_notes",
        "search_notes": "read_notes",
    }


def test_reading_is_on_and_writing_is_off_by_default_inside_one_folder():
    import tomllib

    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    assert (config["read_notes"], config["write_notes"]) == (True, False)
    assert (config["allowed"], config["inbox"], config["vault"]) == (["Assistant"], "Assistant", "")


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ({"vault": ""}, "vault is not set"),
        ({"vault": "/nonexistent-" + SECRET_VALUE}, "vault is not a folder"),
        ({"allowed": []}, "allowed needs at least one folder"),
        ({"allowed": ["../" + SECRET_VALUE]}, "allowed must hold folders inside the vault"),
        ({"allowed": ["/" + SECRET_VALUE]}, "allowed must hold folders inside the vault"),
        ({"inbox": SECRET_VALUE}, "inbox must be one of the allowed folders or inside one"),
        (
            {"inbox": "Assistant/../" + SECRET_VALUE},
            "inbox must be one of the allowed folders or inside one",
        ),
    ],
)
def test_it_will_not_load_with_a_setting_that_opens_more_than_the_vault_or_names_nothing(
    vault, config, reason
):
    config = {"vault": str(vault), **config}
    with pytest.raises(PluginError) as raised:
        load_plugin(FOLDER, config=config)
    assert reason in str(raised.value)
    assert SECRET_VALUE not in str(raised.value)


def test_the_inbox_may_be_a_folder_inside_an_allowed_one(vault):
    load_plugin(FOLDER, config={"vault": str(vault), "inbox": "Assistant/Inbox"})


def test_descriptions_leave_lists_and_reminders_to_the_house_tools():
    plugin = load_plugin(FOLDER, config={"vault": "/"})
    for name in ("make_note", "add_to_note"):
        description = plugin.tools[name].spec["description"]
        assert "to-do" in description and "shopping" in description
        assert "reminders" in description and "house" in description
    for name in ("read_note", "search_notes"):
        assert "notes" in plugin.tools[name].spec["description"]

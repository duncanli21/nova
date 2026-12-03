"""No core setting is left that no core code reads: when an ability moves into a plugin, its
settings leave `Config`, the variable table and the `nova.toml` table with it."""

import ast
import dataclasses
from pathlib import Path

from speakrail import config, nova_config

CORE = Path(config.__file__).resolve().parent
# The names core reads a Config through: the module-level CFG (also as config.CFG) and a
# parameter or local called cfg.
READERS = {"CFG", "cfg"}
# Fields read only inside Config, through one of its properties, which core reads instead.
READ_THROUGH_A_PROPERTY = {
    "ant4": "ant4_triggers",  # CFG.ant4_triggers in harness/session.py
    "decision_bias": "decision_biases",  # CFG.decision_biases in harness/server.py
}


def _reader(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id in READERS
    return isinstance(node, ast.Attribute) and node.attr in READERS


def read_fields() -> set[str]:
    """every `CFG.<name>` / `cfg.<name>` attribute read in core's code (comments and strings do
    not count)"""
    found = set()
    for source in CORE.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and _reader(node.value):
                found.add(node.attr)
    return found


def test_every_config_field_is_read_by_core():
    read = read_fields()
    for field, prop in READ_THROUGH_A_PROPERTY.items():
        assert prop in read, f"{field}: nothing reads {prop} either"
    unread = {f.name for f in dataclasses.fields(config.Config)} - read
    assert unread == set(READ_THROUGH_A_PROPERTY)


def test_the_setting_tables_name_only_config_fields():
    names = {f.name for f in dataclasses.fields(config.Config)}
    tables = {
        "ENV": set(config.ENV),
        "EMPTY_IS_DEFAULT": config.EMPTY_IS_DEFAULT,
        "TUNED": config.TUNED,
        "SETTINGS_ONLY": config.SETTINGS_ONLY,
        "LIVE_SETTINGS": set(config.LIVE_SETTINGS),
        "HOME_STORES": set(config.HOME_STORES),
        "nova_config.SECTIONS": {
            field for keys in nova_config.SECTIONS.values() for field in keys.values()
        },
    }
    assert {name: table - names for name, table in tables.items() if table - names} == {}

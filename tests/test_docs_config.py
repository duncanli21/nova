"""The configuration reference covers every user-settable option.

Every Config field with an environment variable, every `nova.toml` key, every drawer setting and
every plugin setting is named in `docs/configuration.md`; a plugin's settings may be named in its
own README instead. The example file parses and carries every `nova.toml` key at its default.
"""

import dataclasses
import re
import tomllib
from pathlib import Path

from speakrail import config, nova_config

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "configuration.md"
EXAMPLE = ROOT / "config" / "nova.example.toml"
PLUGINS = ROOT / "plugins"

# A guide for writing a plugin; the loader never loads a folder starting with "_", so the example
# file does not carry it.
NEVER_LOADS = {"_template"}

# Config fields deliberately left out of docs/configuration.md, each with its reason. The test
# asserts this is exactly the set of undocumented fields, so a new field cannot be forgotten.
UNDOCUMENTED = {}


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _named(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def _section(text: str, header: str) -> str:
    """The lines of one table, from its header (also a commented one) to the next header."""
    match = re.search(rf"^(?:# )?\[{re.escape(header)}\]$", text, re.MULTILINE)
    assert match, f"{EXAMPLE}: no [{header}] table"
    rest = text[match.end() :]
    end = re.search(r"^(?:# )?\[", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def _commented_value(block: str, key: str) -> str:
    match = re.search(rf"^# {re.escape(key)} = (.+)$", block, re.MULTILINE)
    assert match, f"no commented `{key}` in its table"
    return tomllib.loads(f"value = {match.group(1)}")["value"]


def _plugin_configs() -> dict[str, dict]:
    found = {}
    for manifest in sorted(PLUGINS.glob("*/plugin.toml")):
        found[manifest.parent.name] = tomllib.loads(_text(manifest)).get("config", {})
    return found


def _plugin_readme(name: str) -> str:
    return _text(PLUGINS / name / "README.md")


def test_every_environment_setting_is_documented():
    docs = _text(DOCS)
    undocumented = set()
    for field, (variable, _parse) in config.ENV.items():
        if field in UNDOCUMENTED:
            undocumented.add(field)
            continue
        assert _named(docs, variable), f"{variable} ({field}) is not in docs/configuration.md"
        assert _named(docs, field), f"{field} is not named in docs/configuration.md"
    assert undocumented == set(UNDOCUMENTED)


def test_every_undocumented_field_has_a_reason():
    fields = {field.name for field in dataclasses.fields(config.Config)}
    assert set(UNDOCUMENTED) <= fields
    assert all(reason.strip() for reason in UNDOCUMENTED.values())
    docs = _text(DOCS)
    assert not any(_named(docs, field) for field in UNDOCUMENTED), (
        "allow-listed field is documented"
    )


def test_every_nova_toml_key_is_documented():
    docs = _text(DOCS)
    for section, keys in nova_config.SECTIONS.items():
        assert _named(docs, section), f"[{section}] is not in docs/configuration.md"
        for key in keys:
            assert _named(docs, key), f"{section}.{key} is not in docs/configuration.md"


def test_every_drawer_setting_is_documented():
    docs = _text(DOCS)
    for key in config.LIVE_SETTINGS:
        assert _named(docs, key), f"the drawer setting {key} is not in docs/configuration.md"


def test_every_plugin_setting_is_documented():
    docs = _text(DOCS)
    for name, settings in _plugin_configs().items():
        readme = _plugin_readme(name)
        assert _named(readme, "enabled"), f"plugins/{name}/README.md does not name `enabled`"
        for key in settings:
            assert _named(docs, key) or _named(readme, key), (
                f"plugins/{name}: {key} is in neither docs/configuration.md nor its README"
            )


def test_the_example_file_parses():
    assert isinstance(tomllib.loads(_text(EXAMPLE)), dict)


def test_the_example_carries_every_nova_toml_key_at_its_default():
    text = _text(EXAMPLE)
    defaults = {field.name: field.default for field in dataclasses.fields(config.Config)}
    for section, keys in nova_config.SECTIONS.items():
        block = _section(text, section)
        for key, field in keys.items():
            value = _commented_value(block, key)
            assert value == defaults[field], (
                f"[{section}] {key} is not at its default {defaults[field]}"
            )


def test_the_example_carries_the_gpu_guard_at_its_default():
    text = _text(EXAMPLE)
    block = _section(text, "gpu_guard")
    assert _commented_value(block, "max_used_gb") == nova_config.GPU_GUARD_DEFAULT_GB


def test_the_example_carries_every_plugin_setting_at_its_default():
    text = _text(EXAMPLE)
    for name, settings in _plugin_configs().items():
        if name in NEVER_LOADS:
            continue
        block = _section(text, f"plugins.{name}")
        assert re.search(r"^# enabled = ", block, re.MULTILINE), f"[plugins.{name}] has no enabled"
        for key, default in settings.items():
            assert _commented_value(block, key) == default, (
                f"[plugins.{name}] {key} differs from its default"
            )


def test_the_example_names_the_layout_keys():
    text = _text(EXAMPLE)
    assert re.search(r"^# layout = ", text, re.MULTILINE), "the example does not carry `layout`"
    assert re.search(r"^# layout_file = ", text, re.MULTILINE), (
        "the example does not carry `layout_file`"
    )
    assert re.search(r"^# \[layout_override\]", text, re.MULTILINE), (
        "the example does not carry `layout_override`"
    )

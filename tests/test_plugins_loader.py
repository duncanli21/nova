import asyncio
import dataclasses
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from speakrail import plugins
from speakrail.plugin_api import filter_args
from speakrail.plugin_api.testing import FakeContext

TOOL_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()

{body}
"""


def tool_code(*names: str, extra: str = "") -> str:
    body = "\n".join(
        f'@plugin.tool("{name}", {{"description": "d", "args": {{"city": "str", "n?": "int"}}}})\n'
        f"async def {name}(ctx, city='', n=1):\n    return {{'tool': '{name}'}}\n"
        for name in names
    )
    return TOOL_CODE.format(body=body + extra)


def manifest_text(name: str, /, config: str = "", **fields: str | None) -> str:
    values = {
        "name": f'"{name}"',
        "description": '"A demo."',
        "version": '"0.1.0"',
        "contacts": "[]",
        "hosted_model": "false",
        "secrets": "[]",
        "python_requires": "[]",
        **fields,
    }
    lines = [f"{key} = {value}" for key, value in values.items() if value is not None]
    return "\n".join(lines) + f"\n[config]\n{config}"


def make(root: Path, name: str, code: str | None = None, config: str = "", **fields) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(manifest_text(name, config, **fields), encoding="utf-8")
    (folder / "plugin.py").write_text(code or tool_code(f"{name}_tool"), encoding="utf-8")
    return folder


def run(root: Path, tables: dict, reserved=(), overrides=None):
    return plugins.load(
        [root],
        tables,
        overrides=overrides or {},
        reserved_tools=set(reserved),
        context=lambda loaded: FakeContext(name=loaded.manifest.name, config=loaded.config),
    )


def states(registry) -> dict[str, tuple[str, str]]:
    return {s.name: (s.state, s.reason) for s in registry.statuses}


def plugin_modules(prefix: str = "") -> list[str]:
    return [n for n in sys.modules if n.startswith(f"{plugins.NAMESPACE}.{prefix}")]


@pytest.fixture(autouse=True)
def clean_modules():
    yield
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


def test_nothing_enabled_gives_an_empty_registry_and_off_statuses(tmp_path):
    make(tmp_path, "alpha")
    make(tmp_path, "beta")
    registry = run(tmp_path, {})
    assert registry.tool_names() == []
    assert [(s.name, s.state) for s in registry.statuses] == [("alpha", "off"), ("beta", "off")]
    assert all(s.manifest is not None for s in registry.statuses)
    assert registry.handlers("server_start") == []
    assert registry.prompt_facts() == []
    assert registry.provider("lists") is None
    assert plugin_modules() == []


NAMED_SPEC = {
    "domain": "x {name}",
    "args": {"label?": "string", "{name}": "string"},
    "arg_descriptions": {"label": "what {name} calls it, {x} or {", "other": 5},
    "returns": "{name: state} for {name}",
    "description": "Ask {name}{name}; {x} and a lone { stay. {NAME} too.",
}


def test_fill_name_replaces_the_name_in_the_three_texts_and_nothing_else():
    filled = plugins.slot_check.fill_name(NAMED_SPEC, "Juno")
    assert dict(filled) == {
        "domain": "x {name}",
        "args": {"label?": "string", "{name}": "string"},
        "arg_descriptions": {"label": "what Juno calls it, {x} or {", "other": 5},
        "returns": "{name: state} for Juno",
        "description": "Ask JunoJuno; {x} and a lone { stay. {NAME} too.",
    }
    assert NAMED_SPEC["description"].startswith("Ask {name}")


def test_a_spec_without_the_placeholder_comes_back_equal():
    spec = {"description": "d {x} {", "args": {"city": "str"}, "returns": "{a, b}"}
    assert dict(plugins.slot_check.fill_name(spec, "Juno")) == spec


def test_a_loaded_tool_says_the_name_its_context_gives(tmp_path):
    code = TOOL_CODE.format(
        body='@plugin.tool("named_tool", {"description": "Ask {name}.", '
        '"arg_descriptions": {"q": "for {name}"}, "returns": "{name}\'s answer", '
        '"args": {"q": "string"}})\n'
        "async def named_tool(ctx, q=''):\n    return {}\n"
    )
    make(tmp_path, "named", code)
    registry = plugins.load(
        [tmp_path],
        {"named": {"enabled": True}},
        reserved_tools=set(),
        context=lambda loaded: FakeContext(name="named", assistant_name="Juno"),
    )
    spec = registry.tool("named_tool")[1].spec
    assert (spec["description"], spec["arg_descriptions"]["q"], spec["returns"]) == (
        "Ask Juno.",
        "for Juno",
        "Juno's answer",
    )


def test_disabled_table_is_off_and_never_imported(tmp_path):
    make(tmp_path, "alpha", code="raise RuntimeError('imported')")
    registry = run(tmp_path, {"alpha": {"enabled": False}})
    assert states(registry)["alpha"][0] == "off"


def test_enabled_plugin_registers_its_tools_in_table_order(tmp_path):
    make(tmp_path, "alpha", tool_code("a_one", "a_two"))
    make(tmp_path, "zeta", tool_code("z_one"))
    registry = run(tmp_path, {"zeta": {"enabled": True}, "alpha": {"enabled": True}})
    assert registry.tool_names() == ["z_one", "a_one", "a_two"]
    assert [s.name for s in registry.statuses] == ["zeta", "alpha"]
    assert {s.state for s in registry.statuses} == {"on"}
    loaded, tool = registry.tool("a_two")
    assert (loaded.manifest.name, tool.name) == ("alpha", "a_two")
    assert registry.tool("nope") is None


def test_config_is_defaults_overridden_by_the_table(tmp_path):
    make(
        tmp_path,
        "demo",
        config='colour = "red"\nlevel = 1\nratio = 0.5\nnames = []\nloud = false\n',
    )
    table = {"enabled": True, "level": 4, "ratio": 2, "names": ["a"]}
    loaded, _ = run(tmp_path, {"demo": table}).tool("demo_tool")
    assert dict(loaded.config) == {
        "colour": "red",
        "level": 4,
        "ratio": 2.0,
        "names": ["a"],
        "loud": False,
    }
    assert isinstance(loaded.config["ratio"], float)
    with pytest.raises(TypeError):
        loaded.config["colour"] = "blue"


def test_unknown_config_key_skips_the_plugin_and_names_the_key(tmp_path):
    make(tmp_path, "demo", config='color = "red"\n')
    registry = run(tmp_path, {"demo": {"enabled": True, "colour": "red"}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "plugins.demo.colour" in reason
    assert reason.startswith("nova.toml")
    assert registry.tool_names() == []


MARKER = "ZZ-marker-value"  # stands for a private setting: an address, a position, a list of ids


@pytest.mark.parametrize(
    ("default", "value"),
    [
        ("1", "yes"),
        ("1", True),
        ("false", 1),
        ("[]", "a"),
        ("[]", MARKER),
        ("['x']", MARKER),
        ("'x'", 3),
        ("'x'", [MARKER]),
        ("0.5", False),
    ],
)
def test_wrong_config_type_skips_the_plugin_and_shows_no_value(
    tmp_path, monkeypatch, caplog, capsys, default, value
):
    from speakrail import cli, config

    make(tmp_path, "demo", config=f"key = {default}\n")
    tables = {"demo": {"enabled": True, "key": value}}
    with caplog.at_level("DEBUG"):
        registry = run(tmp_path, tables)
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "plugins.demo.key" in reason
    monkeypatch.setattr(config, "plugin_dirs", lambda: [tmp_path])
    monkeypatch.setattr(config, "plugin_settings", lambda: (None, tables, {}))
    assert cli.main(["plugin", "list"]) == 0
    assert MARKER not in capsys.readouterr().out + caplog.text + reason


def test_import_error_skips_the_plugin_and_loads_the_next(tmp_path):
    make(tmp_path, "broken", code="import not_a_real_module_for_nova\n")
    make(tmp_path, "fine", tool_code("fine_tool"))
    registry = run(tmp_path, {"broken": {"enabled": True}, "fine": {"enabled": True}})
    assert states(registry)["broken"][0] == "skipped"
    assert states(registry)["broken"][1] == "import failed: ModuleNotFoundError"
    assert states(registry)["fine"][0] == "on"
    assert registry.tool_names() == ["fine_tool"]
    assert plugin_modules("broken") == []


def test_a_failing_import_leaves_no_half_imported_module_and_a_reload_is_fresh(tmp_path):
    folder = make(tmp_path, "demo", code="from . import helper\n")
    (folder / "helper.py").write_text("raise ValueError('boom')\n", encoding="utf-8")
    registry = run(tmp_path, {"demo": {"enabled": True}})
    assert states(registry)["demo"][1] == "import failed: ValueError"
    assert plugin_modules("demo") == []

    (folder / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (folder / "plugin.py").write_text(tool_code("demo_tool"), encoding="utf-8")
    first = run(tmp_path, {"demo": {"enabled": True}})
    second = run(tmp_path, {"demo": {"enabled": True}})
    assert first.tool("demo_tool")[0].plugin is not second.tool("demo_tool")[0].plugin


def test_a_registration_error_skips_the_plugin(tmp_path):
    make(tmp_path, "demo", TOOL_CODE.format(body='plugin.on("server_strat")(print)\n'))
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "server_strat" in reason


def test_a_module_without_plugin_is_skipped(tmp_path):
    make(tmp_path, "demo", code="x = 1\n")
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "plugin = Plugin()" in reason


@pytest.mark.parametrize("broken", ["missing name", "name differs", "not toml", "bad name"])
def test_malformed_manifest_skips_the_plugin(tmp_path, broken):
    folder = make(tmp_path, "demo")
    text = {
        "missing name": manifest_text("demo", name=None),
        "name differs": manifest_text("other"),
        "not toml": "this is = = not toml",
        "bad name": manifest_text("Demo"),
    }[broken]
    (folder / "plugin.toml").write_text(text, encoding="utf-8")
    registry = run(tmp_path, {"demo": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "plugin.toml" in reason
    assert registry.tool_names() == []


def test_a_folder_without_a_manifest_and_a_misspelled_manifest_key_are_skipped(tmp_path):
    (tmp_path / "empty").mkdir()
    make(tmp_path, "typo", python_require="[]")
    found = states(run(tmp_path, {}))
    assert found["empty"][0] == "skipped"
    assert found["typo"][0] == "skipped"
    assert "python_require" in found["typo"][1]


def test_tool_named_like_a_builtin_skips_the_plugin(tmp_path):
    make(tmp_path, "demo", tool_code("get_time", "demo_tool"))
    registry = run(tmp_path, {"demo": {"enabled": True}}, reserved={"get_time"})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "get_time" in reason
    assert registry.tool_names() == []


def test_tool_named_like_an_earlier_plugins_skips_the_later_one(tmp_path):
    make(tmp_path, "first", tool_code("shared", "first_only"))
    make(tmp_path, "second", tool_code("second_only", "shared"))
    registry = run(tmp_path, {"first": {"enabled": True}, "second": {"enabled": True}})
    found = states(registry)
    assert found["first"][0] == "on"
    assert found["second"][0] == "skipped"
    assert "shared" in found["second"][1]
    assert "first" in found["second"][1]
    assert registry.tool_names() == ["shared", "first_only"]


def test_missing_python_requirement_is_reported_not_installed(tmp_path):
    make(tmp_path, "demo", python_requires='["no_such_package_for_nova", "json"]')
    registry = run(tmp_path, {"demo": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "no_such_package_for_nova" in reason
    assert "not installed" in reason
    assert "json" not in reason
    assert plugin_modules("demo") == []


def test_check_reason_is_the_status_reason(tmp_path):
    code = tool_code(
        "demo_tool",
        extra=(
            "@plugin.check\ndef ready(ctx):\n"
            "    return None if ctx.config['ok'] else 'no calendars listed'\n"
        ),
    )
    make(tmp_path, "demo", code, config="ok = true\n")
    registry = run(tmp_path, {"demo": {"enabled": True, "ok": False}})
    assert states(registry)["demo"] == ("skipped", "no calendars listed")
    assert registry.tool_names() == []
    assert states(run(tmp_path, {"demo": {"enabled": True}}))["demo"][0] == "on"


def test_a_check_that_raises_skips_the_plugin(tmp_path):
    code = tool_code(
        "demo_tool", extra="@plugin.check\ndef ready(ctx):\n    raise OSError('disk')\n"
    )
    make(tmp_path, "demo", code)
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert reason == "check ready failed: OSError"


def test_same_name_in_two_dirs_is_skipped(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    make(one, "demo")
    make(two, "demo")
    make(two, "other")
    registry = plugins.load(
        [one, two],
        {"demo": {"enabled": True}, "other": {"enabled": True}},
        reserved_tools=set(),
        context=lambda loaded: FakeContext(),
    )
    found = states(registry)
    assert found["demo"][0] == "skipped"
    assert str(one) in found["demo"][1]
    assert str(two) in found["demo"][1]
    assert found["other"][0] == "on"
    assert registry.tool_names() == ["other_tool"]
    assert [s.name for s in registry.statuses].count("demo") == 1


def test_table_for_an_unknown_plugin_is_reported(tmp_path):
    make(tmp_path, "demo")
    registry = run(tmp_path, {"ghost": {"enabled": True}, "demo": {"enabled": True}})
    assert states(registry)["ghost"] == ("skipped", "no such plugin")
    assert states(registry)["demo"][0] == "on"
    assert registry.statuses[0].manifest is None


LISTS_CLASS = """
class Lists:
    def __init__(self, label):
        self.label = label

    async def list_add(self, http, list_name, item):
        return {}

    async def todo_add(self, http, text, due, list_name):
        return {}

"""


def test_second_provider_of_a_slot_stays_on_with_its_tools_and_a_note(tmp_path):
    def provider(label: str) -> str:
        return tool_code(
            f"{label}_tool",
            extra=LISTS_CLASS
            + f'@plugin.provides("lists")\ndef lists(ctx):\n    return Lists("{label}")\n',
        )

    make(tmp_path, "first", provider("first"))
    make(tmp_path, "second", provider("second"))
    registry = run(tmp_path, {"first": {"enabled": True}, "second": {"enabled": True}})
    loaded, fn = registry.provider("lists")
    assert (loaded.manifest.name, fn(None).label) == ("first", "first")
    assert states(registry)["second"] == ("on", "")
    note = next(s.note for s in registry.statuses if s.name == "second")
    assert "lists" in note
    assert "first" in note
    assert next(s.note for s in registry.statuses if s.name == "first") == ""
    assert registry.tool_names() == ["first_tool", "second_tool"]
    assert "second on (" + note + ")" in plugins.summary(registry)
    row = next(r for r in plugins.describe(registry) if r["name"] == "second")
    assert row["reason"] == note
    previous = plugins.current()
    plugins.activate(registry)
    try:
        assert plugins.app_context(registry.tool("second_tool")[0]).slot("lists").label == "first"
    finally:
        plugins.activate(previous)


def test_handlers_and_prompt_facts_follow_plugin_order(tmp_path):
    def code(label: str) -> str:
        return tool_code(
            f"{label}_tool",
            extra=(
                f'@plugin.on("session_start")\ndef start(ctx):\n    return "{label}"\n'
                f'@plugin.prompt_fact\ndef fact(ctx):\n    return "{label} fact"\n'
            ),
        )

    make(tmp_path, "alpha", code("alpha"))
    make(tmp_path, "beta", code("beta"))
    registry = run(tmp_path, {"beta": {"enabled": True}, "alpha": {"enabled": True}})
    started = [
        (loaded.manifest.name, fn(None)) for loaded, fn in registry.handlers("session_start")
    ]
    assert started == [("beta", "beta"), ("alpha", "alpha")]
    assert [fn(None) for _, fn in registry.prompt_facts()] == ["beta fact", "alpha fact"]
    assert registry.handlers("session_end") == []


def test_plugin_named_like_a_stdlib_module_loads_and_stdlib_still_imports(tmp_path):
    make(tmp_path, "calendar", tool_code("calendar_tool", extra="import calendar\n"))
    registry = run(tmp_path, {"calendar": {"enabled": True}})
    assert states(registry)["calendar"][0] == "on"
    assert f"{plugins.NAMESPACE}.calendar" in sys.modules
    import calendar

    assert hasattr(calendar, "monthrange")
    assert "calendar" in sys.modules
    assert sys.modules["calendar"] is calendar


def test_relative_import_inside_a_plugin_works(tmp_path):
    folder = make(
        tmp_path,
        "demo",
        "from speakrail.plugin_api import Plugin\nfrom .helper import NAME\n"
        "from .sub.deep import DEEP\n\nplugin = Plugin()\n\n"
        '@plugin.tool(NAME, {"description": DEEP})\nasync def t(ctx):\n    return {}\n',
    )
    (folder / "helper.py").write_text("NAME = 'from_helper'\n", encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub" / "deep.py").write_text("DEEP = 'deep'\n", encoding="utf-8")
    registry = run(tmp_path, {"demo": {"enabled": True}})
    assert registry.tool_names() == ["from_helper"]


def test_underscore_folders_are_not_discovered(tmp_path):
    make(tmp_path, "_template")
    make(tmp_path, ".hidden")
    (tmp_path / "__pycache__").mkdir()
    make(tmp_path, "real")
    manifests, statuses = plugins.discover([tmp_path])
    assert list(manifests) == ["real"]
    assert statuses == []
    registry = run(tmp_path, {"_template": {"enabled": True}})
    assert states(registry)["_template"] == ("skipped", "no such plugin")


def test_missing_plugin_directories_are_fine(tmp_path):
    assert plugins.discover([tmp_path / "nowhere"]) == ({}, [])


def test_discover_reads_the_manifest(tmp_path):
    make(
        tmp_path,
        "demo",
        config='user = ""\ncalendars = []\n',
        contacts='["caldav.example.org"]',
        hosted_model="true",
        secrets='["APP_PASSWORD"]',
        python_requires='["json"]',
    )
    manifest = plugins.discover([tmp_path])[0]["demo"]
    assert manifest.contacts == ("caldav.example.org",)
    assert manifest.hosted_model is True
    assert manifest.secrets == ("APP_PASSWORD",)
    assert manifest.python_requires == ("json",)
    assert dict(manifest.defaults) == {"user": "", "calendars": []}
    assert (manifest.name, manifest.version, manifest.folder) == (
        "demo",
        "0.1.0",
        tmp_path / "demo",
    )


@pytest.mark.parametrize(
    "given", ['["answer"]', '["code", "code"]', '["answer", "code"]', "[]", '"code"', "true"]
)
def test_manifest_agent_purposes_validated(tmp_path, given):
    make(tmp_path, "coder", agent_purposes='["code"]')
    make(tmp_path, "plain")
    make(tmp_path, "bad", agent_purposes=given)
    manifests, statuses = plugins.discover([tmp_path])
    assert manifests["coder"].agent_purposes == ("code",)
    assert manifests["plain"].agent_purposes == ()
    assert "bad" not in manifests
    (bad,) = [s for s in statuses if s.name == "bad"]
    assert bad.state == "skipped"
    assert bad.reason.endswith('plugin.toml: agent_purposes may list only "code"')
    registry = run(tmp_path, {name: {"enabled": True} for name in ("coder", "plain", "bad")})
    found = states(registry)
    assert [found[name][0] for name in ("coder", "plain", "bad")] == ["on", "on", "skipped"]


def test_a_manifest_ability_must_be_text(tmp_path):
    make(tmp_path, "demo", ability="5")
    manifests, statuses = plugins.discover([tmp_path])
    assert "demo" not in manifests
    (bad,) = [s for s in statuses if s.name == "demo"]
    assert bad.reason.endswith("plugin.toml: ability must be a string")


def test_a_manifest_ability_must_be_one_line(tmp_path):
    make(tmp_path, "demo", ability='"""one\ntwo"""')
    manifests, statuses = plugins.discover([tmp_path])
    assert "demo" not in manifests
    (bad,) = [s for s in statuses if s.name == "demo"]
    assert bad.reason.endswith("plugin.toml: ability must be one line")


def test_filter_args_drops_undeclared_names(tmp_path):
    make(tmp_path, "demo", tool_code("demo_tool"))
    _, tool = run(tmp_path, {"demo": {"enabled": True}}).tool("demo_tool")
    assert filter_args(tool.spec, {"city": "Oslo", "n": 2, "old_arg": 1}) == {
        "city": "Oslo",
        "n": 2,
    }
    assert plugins.UNAVAILABLE == {"status": "unavailable"}


def test_current_is_empty_until_activated():
    before = plugins.current()
    assert before.tool_names() == []
    registry = plugins.Registry()
    plugins.activate(registry)
    try:
        assert plugins.current() is registry
    finally:
        plugins.activate(before)


def var(name: str, key: str) -> str:
    return f"NOVA_PLUGIN_{name}_{key}".upper().replace("-", "_")


def test_environment_alone_enables_a_plugin_and_sets_a_dashed_key(tmp_path):
    make(tmp_path, "demo", config="max-items = 5\nname = 'x'\n")
    registry = run(
        tmp_path,
        {},
        overrides={"NOVA_PLUGIN_DEMO_ENABLED": "true", "NOVA_PLUGIN_DEMO_MAX_ITEMS": "7"},
    )
    loaded, _ = registry.tool("demo_tool")
    assert dict(loaded.config) == {"max-items": 7, "name": "x"}


def test_environment_overrides_a_file_value(tmp_path):
    make(tmp_path, "demo", config="level = 1\n")
    registry = run(
        tmp_path, {"demo": {"enabled": True, "level": 2}}, overrides={var("demo", "level"): "3"}
    )
    assert registry.tool("demo_tool")[0].config["level"] == 3
    off = run(tmp_path, {"demo": {"enabled": True}}, overrides={var("demo", "enabled"): "false"})
    assert states(off)["demo"][0] == "off"


def test_a_string_default_keeps_the_raw_text(tmp_path):
    make(tmp_path, "demo", config='city = ""\nflag = "x"\n')
    overrides = {
        var("demo", "enabled"): "true",
        var("demo", "city"): "1234",
        var("demo", "flag"): "true",
    }
    config = run(tmp_path, {}, overrides=overrides).tool("demo_tool")[0].config
    assert (config["city"], config["flag"]) == ("1234", "true")


@pytest.mark.parametrize(
    ("default", "text"),
    [
        ("1", "lots"),
        ("1", "2.5"),
        ("false", "yes"),
        ("[]", "a, b"),
        ("[]", "[1, 2]"),
        ("0.5", "true"),
    ],
)
def test_unparseable_or_wrongly_typed_environment_value_skips_and_names_the_variable(
    tmp_path, default, text
):
    make(tmp_path, "demo", config=f"key = {default}\n")
    overrides = {var("demo", "enabled"): "true", var("demo", "key"): text}
    state, reason = states(run(tmp_path, {}, overrides=overrides))["demo"]
    assert state == "skipped"
    assert "NOVA_PLUGIN_DEMO_KEY" in reason
    assert "nova.toml" not in reason


def test_environment_list_values_follow_the_default_element_type(tmp_path):
    make(tmp_path, "demo", config="names = []\nnums = [1, 2]\n")
    ok = {var("demo", "enabled"): "true", var("demo", "names"): '["a"]', var("demo", "nums"): "[3]"}
    assert states(run(tmp_path, {}, overrides=ok))["demo"][0] == "on"
    for key, text in (("names", "[1]"), ("nums", '["a"]'), ("nums", "[1.5]")):
        bad = {var("demo", "enabled"): "true", var("demo", key): text}
        assert states(run(tmp_path, {}, overrides=bad))["demo"][0] == "skipped"


def test_enabled_from_the_environment_must_be_a_toml_bool(tmp_path):
    make(tmp_path, "demo")
    state, reason = states(run(tmp_path, {}, overrides={var("demo", "enabled"): "yes"}))["demo"]
    assert state == "skipped"
    assert "NOVA_PLUGIN_DEMO_ENABLED" in reason


def test_a_variable_for_an_unknown_key_skips_the_plugin_naming_the_variable(tmp_path):
    make(tmp_path, "demo", config="level = 1\n")
    registry = run(tmp_path, {"demo": {"enabled": True}}, overrides={var("demo", "colour"): "red"})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "NOVA_PLUGIN_DEMO_COLOUR" in reason
    assert registry.tool_names() == []


def test_a_variable_for_no_discovered_plugin_is_ignored(tmp_path):
    make(tmp_path, "demo")
    registry = run(
        tmp_path, {}, overrides={"NOVA_PLUGIN_GHOST_ENABLED": "true", "NOVA_PLUGIN_": "x"}
    )
    assert [(s.name, s.state) for s in registry.statuses] == [("demo", "off")]


def test_the_longest_plugin_name_takes_the_variable(tmp_path):
    make(tmp_path, "a", tool_code("a_tool"), config="b_c = 0\n")
    make(tmp_path, "a_b", tool_code("ab_tool"), config="c = 0\n")
    overrides = {
        "NOVA_PLUGIN_A_ENABLED": "true",
        "NOVA_PLUGIN_A_B_ENABLED": "true",
        "NOVA_PLUGIN_A_B_C": "5",
    }
    registry = run(tmp_path, {}, overrides=overrides)
    assert registry.tool("ab_tool")[0].config["c"] == 5
    assert registry.tool("a_tool")[0].config["b_c"] == 0


def test_a_shorter_plugin_name_takes_the_variable_when_the_longer_has_no_such_key(tmp_path):
    make(tmp_path, "a", config="b_c = 0\n")
    make(tmp_path, "a_b", config="x = 0\n")
    registry = run(
        tmp_path, {}, overrides={"NOVA_PLUGIN_A_ENABLED": "true", "NOVA_PLUGIN_A_B_C": "5"}
    )
    assert registry.tool("a_tool")[0].config["b_c"] == 5
    assert states(registry)["a_b"][0] == "off"


def test_environment_only_plugins_come_after_the_file_tables_in_name_order(tmp_path):
    for name in ("zeta", "alpha", "mid", "beta"):
        make(tmp_path, name)
    overrides = {var("mid", "enabled"): "true", var("beta", "enabled"): "true"}
    registry = run(
        tmp_path, {"zeta": {"enabled": True}, "alpha": {"enabled": True}}, overrides=overrides
    )
    assert registry.tool_names() == ["zeta_tool", "alpha_tool", "beta_tool", "mid_tool"]
    assert [s.name for s in registry.statuses] == ["zeta", "alpha", "beta", "mid"]


@pytest.mark.parametrize("raiser", [SystemExit(3), SystemExit(), RuntimeError("odd")])
def test_plugin_code_that_exits_at_import_is_a_skip(tmp_path, raiser):
    make(tmp_path, "demo", code=f"raise {raiser!r}\n")
    make(tmp_path, "fine")
    registry = run(tmp_path, {"demo": {"enabled": True}, "fine": {"enabled": True}})
    assert states(registry)["demo"][0] == "skipped"
    assert states(registry)["fine"][0] == "on"
    assert plugin_modules("demo") == []


def test_a_check_that_exits_is_a_skip(tmp_path):
    code = tool_code("demo_tool", extra="@plugin.check\ndef ready(ctx):\n    raise SystemExit(1)\n")
    make(tmp_path, "demo", code)
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "SystemExit" in reason


def test_keyboard_interrupt_is_not_swallowed(tmp_path):
    make(tmp_path, "demo", code="raise KeyboardInterrupt\n")
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, {"demo": {"enabled": True}})
    assert plugin_modules("demo") == []


@pytest.mark.parametrize("raiser", [SystemExit(2), RuntimeError("parent broke")])
def test_a_requirement_whose_check_raises_is_a_skip_naming_it(tmp_path, monkeypatch, raiser):
    make(tmp_path, "demo", python_requires='["pkg.sub"]')

    def find_spec(name):
        raise raiser

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "pkg.sub" in reason


@pytest.mark.parametrize("result", ["", False, 0, 3, ["x"]])
def test_a_check_must_return_none_or_a_reason_string(tmp_path, result):
    code = tool_code("demo_tool", extra=f"@plugin.check\ndef ready(ctx):\n    return {result!r}\n")
    make(tmp_path, "demo", code)
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "returned" in reason


def test_a_context_factory_that_raises_is_a_skip(tmp_path):
    code = tool_code("demo_tool", extra="@plugin.check\ndef ready(ctx):\n    return None\n")
    make(tmp_path, "demo", code)
    make(tmp_path, "fine")

    def context(loaded):
        if loaded.manifest.name == "demo":
            raise OSError("no data dir")
        return FakeContext()

    registry = plugins.load(
        [tmp_path],
        {"demo": {"enabled": True}, "fine": {"enabled": True}},
        reserved_tools=set(),
        context=context,
    )
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert reason == "no context could be built: OSError"
    assert states(registry)["fine"][0] == "on"


def test_an_entry_that_is_not_a_table_skips_that_plugin_only(tmp_path):
    make(tmp_path, "demo")
    make(tmp_path, "fine")
    registry = run(tmp_path, {"demo": 3, "fine": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "plugins.demo" in reason
    assert states(registry)["fine"][0] == "on"


@pytest.mark.parametrize(
    "config",
    [
        "nested = {a = 1}\n",
        "mixed = [1, 'a']\n",
        "enabled = true\n",
        "mixedn = [1, 2.5]\n",
        "deep = [[1]]\n",
    ],
)
def test_manifest_config_must_be_flat_and_not_name_enabled(tmp_path, config):
    make(tmp_path, "demo", config=config)
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "plugin.toml" in reason


def test_a_file_list_must_hold_the_default_element_type(tmp_path):
    make(tmp_path, "demo", config='names = ["a"]\n')
    state, reason = states(run(tmp_path, {"demo": {"enabled": True, "names": [1]}}))["demo"]
    assert state == "skipped"
    assert "plugins.demo.names" in reason


def test_an_unreadable_directory_is_one_skipped_status_and_the_others_load(tmp_path):
    locked, open_dir = tmp_path / "locked", tmp_path / "open"
    locked.mkdir()
    make(open_dir, "fine")
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("permissions are not enforced for this user")
        registry = plugins.load(
            [locked, open_dir],
            {"fine": {"enabled": True}},
            reserved_tools=set(),
            context=lambda loaded: FakeContext(),
        )
    finally:
        locked.chmod(0o700)
    [bad] = [s for s in registry.statuses if s.name == str(locked)]
    assert bad.state == "skipped"
    assert "PermissionError" in bad.reason
    assert states(registry)["fine"][0] == "on"


def test_the_same_directory_given_twice_is_not_a_duplicate(tmp_path):
    make(tmp_path / "plugins", "demo")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "plugins")
    registry = plugins.load(
        [tmp_path / "plugins", link, tmp_path / "plugins" / ".." / "plugins"],
        {"demo": {"enabled": True}},
        reserved_tools=set(),
        context=lambda loaded: FakeContext(),
    )
    assert states(registry)["demo"][0] == "on"


def test_several_unknown_keys_are_all_named_sorted(tmp_path):
    make(tmp_path, "demo", config="level = 1\n")
    registry = run(tmp_path, {"demo": {"enabled": True, "zed": 1, "alpha": 2}})
    reason = states(registry)["demo"][1]
    assert reason.index("plugins.demo.alpha") < reason.index("plugins.demo.zed")
    folder = make(tmp_path, "other")
    (folder / "plugin.toml").write_text(
        manifest_text("other", zeta="1", beta="2"), encoding="utf-8"
    )
    reason = states(run(tmp_path, {"other": {"enabled": True}}))["other"][1]
    assert reason.index("beta") < reason.index("zeta")


def test_load_removes_the_modules_of_an_earlier_load(tmp_path):
    make(tmp_path, "one")
    make(tmp_path, "two")
    run(tmp_path, {"one": {"enabled": True}})
    assert plugin_modules("one")
    run(tmp_path, {"two": {"enabled": True}})
    assert plugin_modules("one") == []
    assert plugin_modules("two")


def provider_code(slot: str, body: str) -> str:
    return tool_code(
        "p_tool", extra=f'{body}\n@plugin.provides("{slot}")\ndef p(ctx):\n    return Obj()\n'
    )


def test_a_provider_of_an_unknown_slot_is_skipped_naming_the_valid_slots(tmp_path):
    make(tmp_path, "demo", provider_code("listz", "class Obj:\n    pass\n"))
    registry = run(tmp_path, {"demo": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "'listz'" in reason
    for valid in ("lists", "notify", "home_position"):
        assert valid in reason
    assert registry.tool_names() == []
    assert registry.provider("listz") is None


def test_a_provider_object_missing_a_method_is_skipped_naming_slot_and_method(tmp_path):
    body = "class Obj:\n    async def list_add(self, http, list_name, item):\n        return {}\n"
    make(tmp_path, "demo", provider_code("lists", body))
    registry = run(tmp_path, {"demo": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "'lists'" in reason
    assert "todo_add" in reason
    assert "list_add" not in reason.replace("todo_add", "")
    assert registry.tool_names() == []


def test_a_method_that_is_not_callable_counts_as_missing(tmp_path):
    body = "class Obj:\n    notify = None\n"
    make(tmp_path, "demo", provider_code("notify", body))
    state, reason = states(run(tmp_path, {"demo": {"enabled": True}}))["demo"]
    assert state == "skipped"
    assert "notify" in reason


def test_a_provider_that_raises_at_load_skips_the_plugin_naming_slot_and_error(tmp_path):
    code = tool_code(
        "p_tool", extra='@plugin.provides("notify")\ndef p(ctx):\n    raise ValueError("boom")\n'
    )
    make(tmp_path, "demo", code)
    registry = run(tmp_path, {"demo": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "notify" in reason
    assert "ValueError" in reason
    assert registry.tool_names() == []


# What a plugin's exception says: a reason, log line or summary holding it echoed the text.
ERROR_MARK = "zz_error_text_marker"
RAISES_MARK = f"raise RuntimeError({ERROR_MARK!r})"
# where a plugin's code can raise while it loads, and the part of the reason that names it
RAISING_PLACES = {
    "import": (RAISES_MARK + "\n", "import failed: RuntimeError"),
    "provider": (
        tool_code("p_tool", extra=f'@plugin.provides("notify")\ndef p(ctx):\n    {RAISES_MARK}\n'),
        "provider of slot 'notify' failed: RuntimeError",
    ),
    "check": (
        tool_code("p_tool", extra=f"@plugin.check\ndef ready(ctx):\n    {RAISES_MARK}\n"),
        "check ready failed: RuntimeError",
    ),
    "requirement": (None, "not importable: pkg.sub (RuntimeError)"),
}


@pytest.mark.parametrize("place", RAISING_PLACES)
def test_a_plugins_exception_reaches_the_log_summary_and_list_by_its_type_only(
    tmp_path, monkeypatch, caplog, place
):
    """its text may hold a setting's value or a secret: the log line, the console summary and
    `plugin list`'s REASON column name the exception's type and never its text"""
    from speakrail.plugins import report

    code, reason = RAISING_PLACES[place]
    if place == "requirement":

        def find_spec(name):
            raise RuntimeError(ERROR_MARK)

        monkeypatch.setattr(importlib.util, "find_spec", find_spec)
        make(tmp_path, "demo", python_requires='["pkg.sub"]')
    else:
        make(tmp_path, "demo", code)
    with caplog.at_level("DEBUG"):
        registry = run(tmp_path, {"demo": {"enabled": True}})
    state = states(registry)["demo"]
    (row,) = report.describe(registry)
    assert state[0] == "skipped" and reason in state[1], state
    assert row["reason"] == state[1]
    for said in (state[1], report.summary(registry), caplog.text):
        assert ERROR_MARK not in said


def test_a_context_that_cannot_be_built_is_named_by_its_type_only(tmp_path):
    def context(loaded):
        raise RuntimeError(ERROR_MARK)

    code = tool_code("demo_tool", extra="@plugin.check\ndef ready(ctx):\n    return None\n")
    make(tmp_path, "demo", code)
    tables = {"demo": {"enabled": True}}
    registry = plugins.load([tmp_path], tables, reserved_tools=set(), context=context)
    assert states(registry)["demo"] == ("skipped", "no context could be built: RuntimeError")


def test_a_context_that_cannot_be_built_for_the_names_alone_is_named_by_its_type_only(
    tmp_path, caplog
):
    """a plugin with no check builds its context first to fill the assistant's name"""
    from speakrail.plugins import report

    def context(loaded):
        raise RuntimeError(ERROR_MARK)

    make(tmp_path, "demo", tool_code("demo_tool"))
    with caplog.at_level("DEBUG"):
        registry = plugins.load(
            [tmp_path], {"demo": {"enabled": True}}, reserved_tools=set(), context=context
        )
    assert states(registry)["demo"] == ("skipped", "no context could be built: RuntimeError")
    for said in (report.summary(registry), caplog.text):
        assert ERROR_MARK not in said


def test_a_good_provider_is_built_once_at_load(tmp_path):
    body = (
        "BUILT = []\n"
        "class Obj:\n"
        "    async def notify(self, http, text, *, title=''):\n        return True\n"
    )
    code = provider_code("notify", body).replace(
        "return Obj()", "BUILT.append(1)\n    return Obj()"
    )
    make(tmp_path, "demo", code)
    registry = run(tmp_path, {"demo": {"enabled": True}})
    assert states(registry)["demo"] == ("on", "")
    previous = plugins.current()
    plugins.activate(registry)
    try:
        loaded, _ = registry.provider("notify")
        built = plugins.app_context(loaded).slot("notify")
        assert plugins.app_context(loaded).slot("notify") is built
        assert sys.modules["nova_plugins.demo"].BUILT == [1]
    finally:
        plugins.activate(previous)


@pytest.mark.parametrize("error", ["RuntimeError", "SystemExit"])
def test_a_provider_attribute_that_raises_at_load_skips_the_plugin_instead_of_crashing(
    tmp_path, error
):
    body = f"class Obj:\n    @property\n    def notify(self):\n        raise {error}('boom')\n"
    make(tmp_path, "demo", provider_code("notify", body))
    registry = run(tmp_path, {"demo": {"enabled": True}})
    state, reason = states(registry)["demo"]
    assert state == "skipped"
    assert "notify" in reason


def test_a_plugin_skipped_after_its_provider_spawned_has_that_task_cancelled(tmp_path, caplog):
    code = tool_code(
        "p_tool",
        extra="""
import asyncio
import logging


async def forever():
    logging.getLogger("spawn_probe").warning("forever started")
    await asyncio.sleep(30)


class Good:
    async def list_add(self, http, list_name, item):
        return {}

    async def todo_add(self, http, text, due, list_name):
        return {}


class Bad:
    pass


@plugin.provides("lists")
def lists(ctx):
    ctx.spawn(forever())
    return Good()


@plugin.provides("notify")
def notify(ctx):
    return Bad()
""",
    )
    make(tmp_path, "demo", code)

    async def main():
        registry = plugins.load(
            [tmp_path],
            {"demo": {"enabled": True}},
            reserved_tools=set(),
            context=plugins.app_context,
        )
        await asyncio.sleep(0.01)
        return states(registry)["demo"][0], len(asyncio.all_tasks())

    # Cancelled before it ever ran: nothing of the skipped plugin is left in the loop.
    assert asyncio.run(main()) == ("skipped", 1)
    assert not [r for r in caplog.records if r.name == "spawn_probe"]


DECLINING = (
    "class Obj:\n"
    "    async def notify(self, http, text, *, title=''):\n        return True\n"
    "{extra}"
    '@plugin.provides("notify")\n'
    "def p(ctx):\n    return {answer}\n"
)


def declining(answer: str, label: str = "p") -> str:
    return tool_code(f"{label}_tool", extra=DECLINING.format(extra="", answer=answer))


def test_a_provider_that_returns_none_declines_the_slot_and_the_plugin_stays_on(tmp_path):
    make(tmp_path, "demo", declining("None", "demo"))
    registry = run(tmp_path, {"demo": {"enabled": True}})
    assert states(registry)["demo"] == ("on", "")
    assert registry.provider("notify") is None
    assert registry.owner_of_slot("notify") is None
    assert "notify" not in registry.built_slots
    assert registry.tool_names() == ["demo_tool"]
    assert next(s.note for s in registry.statuses) == ""


def test_a_declined_slot_stays_free_for_another_plugin(tmp_path):
    make(tmp_path, "first", declining("None", "first"))
    make(tmp_path, "second", declining("Obj()", "second"))
    registry = run(tmp_path, {"first": {"enabled": True}, "second": {"enabled": True}})
    assert states(registry) == {"first": ("on", ""), "second": ("on", "")}
    loaded, _ = registry.provider("notify")
    assert loaded.manifest.name == "second"
    assert next(s.note for s in registry.statuses if s.name == "second") == ""


def test_declining_one_slot_does_not_stop_the_plugins_other_slots(tmp_path):
    body = (
        "class Pos:\n    async def home_position(self, http):\n        return None\n"
        '@plugin.provides("home_position")\ndef pos(ctx):\n    return Pos()\n'
    )
    code = tool_code("demo_tool", extra=DECLINING.format(extra=body, answer="None"))
    make(tmp_path, "demo", code)
    registry = run(tmp_path, {"demo": {"enabled": True}})
    assert states(registry)["demo"] == ("on", "")
    assert registry.provider("home_position") is not None and registry.provider("notify") is None


AGENT_CODE = """
import json

from speakrail.plugin_api import Plugin

plugin = Plugin()


class Agent:
    tool = json.loads({tool!r})
    spec = json.loads({spec!r})
    fact = json.loads({fact!r})
    limit_s = json.loads({limit_s!r})

    async def run(self, job):
        return {{"answer": "done"}}

    def forget(self, key):
        pass
{extra}

@plugin.provides("agent")
def agent(ctx):
    return Agent()
"""
AGENT_SPEC = {"description": "Hand {name} a task.", "args": {"task": "string"}}
AGENT_FACT = "{name} can hand tasks to an agent."
# Core's tool names, as the server reserves them (core_tools.CORE_TOOL_NAMES).
CORE_NAMES = {"claude_code", "ask_frontier", "web_search", "reset_chat", "task_status"}
# In every refused value: a reason that quoted the value would contain it.
MARK = "zz_marked_value"


def agent_code(extra: str = "", **values) -> str:
    given = {"tool": "helper_agent", "spec": AGENT_SPEC, "fact": AGENT_FACT, "limit_s": 900}
    encoded = {key: json.dumps(value) for key, value in {**given, **values}.items()}
    return AGENT_CODE.format(extra=extra, **encoded)


def agent_refusal(tmp_path: Path, extra: str = "", **values) -> tuple[str, str]:
    make(tmp_path, "demo", agent_code(extra, **values))
    registry = run(tmp_path, {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert "agent" not in registry.built_slots
    return states(registry)["demo"]


def raising(attribute: str) -> str:
    return f"    @property\n    def {attribute}(self):\n        raise ValueError({MARK!r})\n"


def test_an_agent_provider_is_read_once_at_load_with_the_name_filled_in(tmp_path):
    reads = (
        "    reads = []\n\n"
        "    def __getattribute__(self, key):\n"
        "        if key in ('tool', 'spec', 'fact', 'limit_s'):\n"
        "            type(self).reads.append(key)\n"
        "        return object.__getattribute__(self, key)\n"
    )
    make(tmp_path, "demo", agent_code(reads))
    registry = run(tmp_path, {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")
    agent = registry.built_slots["agent"]
    assert (agent.tool, agent.limit_s) == ("helper_agent", 900)
    assert dict(agent.spec) == {"description": "Hand Assistant a task.", "args": {"task": "string"}}
    assert agent.fact == "Assistant can hand tasks to an agent."
    assert sys.modules["nova_plugins.demo"].Agent.reads == ["tool", "spec", "fact", "limit_s"]


def test_an_agent_provider_may_take_the_trained_hand_off_name(tmp_path):
    make(tmp_path, "demo", agent_code(tool="claude_code"))
    registry = run(tmp_path, {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")
    assert registry.built_slots["agent"].tool == "claude_code"


def test_the_spec_name_is_filled_by_the_loaders_fill_name(tmp_path, monkeypatch):
    from speakrail.plugins import slot_check

    calls = []
    real = slot_check.fill_name
    monkeypatch.setattr(
        slot_check, "fill_name", lambda spec, name: calls.append(name) or real(spec, name)
    )
    make(tmp_path, "demo", agent_code(tool="helper_agent"))
    registry = run(tmp_path, {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert calls == ["Assistant"]
    assert registry.built_slots["agent"].spec["description"] == "Hand Assistant a task."


REFUSED = "provider of slot 'agent': "


def test_an_agent_tool_name_outside_the_pattern_is_refused_without_the_name(tmp_path):
    for n, bad in enumerate(["Zz_marked_value", "zz-marked-value", "", "z" * 65, 7]):
        state = agent_refusal(tmp_path / str(n), tool=bad)
        assert state == ("skipped", REFUSED + "its tool name must match [a-z][a-z0-9_]{0,63}")


def test_an_agent_tool_name_that_is_a_core_tools_is_refused(tmp_path):
    state = agent_refusal(tmp_path, tool="ask_frontier")
    assert state == ("skipped", REFUSED + "its tool name is a core tool's")


def test_an_agent_spec_without_a_text_description_is_refused(tmp_path):
    cases = [{"args": {}}, {"description": "  "}, {"description": ["zz_marked_value"]}, MARK]
    for n, bad in enumerate(cases):
        state = agent_refusal(tmp_path / str(n), spec=bad)
        assert state == ("skipped", REFUSED + "its spec needs a text description")


def test_an_agent_spec_that_takes_no_task_is_refused(tmp_path):
    """core reads the task from `task` alone: any other spec would always get "empty task" """
    described = {"description": "Hand {name} a task."}
    cases = [described, {**described, "args": {"prompt": "string"}}, {**described, "args": MARK}]
    for n, bad in enumerate(cases):
        state = agent_refusal(tmp_path / str(n), spec=bad)
        assert state == ("skipped", REFUSED + "its spec must take a task")


def test_an_agent_spec_whose_task_is_optional_or_beside_context_loads(tmp_path):
    for n, args in enumerate([{"task": "string", "context?": "string"}, {"task?": "string"}]):
        spec = {"description": "Hand {name} a task.", "args": args}
        make(tmp_path / str(n), "demo", agent_code(spec=spec))
        registry = run(tmp_path / str(n), {"demo": {"enabled": True}}, reserved=CORE_NAMES)
        assert states(registry)["demo"] == ("on", ""), args


ASYNC_FORGET = "\n    async def forget(self, key):\n        pass\n"


def test_an_agent_whose_forget_is_async_is_refused(tmp_path):
    """core calls forget without awaiting it: an async one would never drop anything"""
    state = agent_refusal(tmp_path, ASYNC_FORGET)
    assert state == ("skipped", REFUSED + "its forget must not be async")


def test_an_agent_spec_over_the_size_as_json_is_refused(tmp_path):
    spec = {"description": MARK + "x" * 3990}
    assert agent_refusal(tmp_path / "over", spec=spec) == (
        "skipped",
        REFUSED + "its spec is over 4000 characters as JSON",
    )
    # 4000 characters exactly: {"description": "...", "args": {"task": "string"}} wraps the text
    # in 47 characters
    at = {"description": "x" * (4000 - 47), "args": AGENT_SPEC["args"]}
    make(tmp_path / "at", "demo", agent_code(spec=at))
    registry = run(tmp_path / "at", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")


def test_an_agent_spec_that_is_not_json_data_is_refused(tmp_path):
    extra = "    spec = {'description': 'd', 'args': {1, 2}}\n"
    state = agent_refusal(tmp_path, extra)
    assert state == ("skipped", REFUSED + "its spec is not JSON data")


def test_an_agent_fact_that_is_not_text_is_refused(tmp_path):
    state = agent_refusal(tmp_path, fact=[MARK])
    assert state == ("skipped", REFUSED + "its fact must be text")


def test_an_agent_fact_over_the_plugin_fact_limit_is_refused(tmp_path, monkeypatch):
    from speakrail import config

    monkeypatch.setattr(
        config, "CFG", dataclasses.replace(config.CFG, plugin_fact_max_chars=len(MARK) + 5)
    )
    state = agent_refusal(tmp_path / "over", fact=MARK + "x" * 6)
    assert state == ("skipped", REFUSED + f"its fact is over {len(MARK) + 5} characters")
    make(tmp_path / "at", "demo", agent_code(fact=MARK + "x" * 5))
    registry = run(tmp_path / "at", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")


def test_an_agent_limit_outside_one_to_an_hour_is_refused(tmp_path):
    for n, bad in enumerate([0.5, 3601, -1, "900", True, None]):
        state = agent_refusal(tmp_path / str(n), limit_s=bad)
        assert state == ("skipped", REFUSED + "its limit_s must be a number from 1 to 3600"), bad
    extra = "    limit_s = float('nan')\n"
    state = agent_refusal(tmp_path / "nan", extra)
    assert state == ("skipped", REFUSED + "its limit_s must be a number from 1 to 3600")
    for n, good in enumerate([1, 3600, 1.5]):
        make(tmp_path / f"ok{n}", "demo", agent_code(limit_s=good))
        registry = run(tmp_path / f"ok{n}", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
        assert states(registry)["demo"] == ("on", "")


HOSTILE_LIMIT = f"""
    class _Seconds(float):
        def __ge__(self, other):
            raise ValueError({MARK!r})

        __le__ = __gt__ = __lt__ = __eq__ = __ge__

    limit_s = _Seconds(900)
"""


def test_an_agent_limit_that_is_a_float_subclass_is_refused_without_running_it(tmp_path, caplog):
    """its comparisons are the plugin's code, and slots.problem runs outside any try"""
    with caplog.at_level("DEBUG"):
        state = agent_refusal(tmp_path, HOSTILE_LIMIT)
    assert state == ("skipped", REFUSED + "its limit_s must be a number from 1 to 3600")
    assert MARK not in caplog.text


def test_an_agent_limit_that_is_a_plain_int_or_float_still_loads(tmp_path):
    for n, good in enumerate([900, 900.0]):
        make(tmp_path / str(n), "demo", agent_code(limit_s=good))
        registry = run(tmp_path / str(n), {"demo": {"enabled": True}}, reserved=CORE_NAMES)
        assert states(registry)["demo"] == ("on", ""), good


FRONTIER_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Frontier:
{extra}
    async def ask(self, job):
        return {{"answer": "yes"}}


@plugin.provides("frontier")
def frontier(ctx):
    return Frontier()
"""


def test_a_frontier_limit_that_is_a_float_subclass_is_refused_without_running_it(tmp_path):
    make(tmp_path, "demo", FRONTIER_CODE.format(extra=HOSTILE_LIMIT))
    registry = run(tmp_path, {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert "frontier" not in registry.built_slots
    assert states(registry)["demo"] == (
        "skipped",
        "provider of slot 'frontier': its limit_s must be a number from 1 to 3600",
    )


def test_an_agent_open_command_is_read_once_at_load_and_none_without_one(tmp_path):
    make(tmp_path / "none", "demo", agent_code())
    registry = run(tmp_path / "none", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert registry.built_slots["agent"].open_command is None
    reads = (
        "    reads = []\n\n"
        "    @property\n"
        "    def open_command(self):\n"
        "        type(self).reads.append(1)\n"
        "        return 'agent open {session}'\n"
    )
    make(tmp_path / "set", "demo", agent_code(reads))
    registry = run(tmp_path / "set", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")
    assert registry.built_slots["agent"].open_command == "agent open {session}"
    assert sys.modules["nova_plugins.demo"].Agent.reads == [1]


def test_an_agent_open_command_without_session_as_its_one_field_is_refused_without_it(tmp_path):
    bad = [MARK, MARK + " {session} {other}", MARK + " {}", MARK + " {session", 7, ""]
    bad += [MARK + " {session!r}", MARK + " {session:>99999999}", MARK + " {session!s:}"]
    for n, value in enumerate(bad):
        state = agent_refusal(tmp_path / str(n), f"    open_command = {value!r}\n")
        assert state == (
            "skipped",
            REFUSED + "its open_command must be text whose one field is {session}",
        ), value


def test_an_agent_attribute_whose_read_raises_is_refused_by_type_only(tmp_path):
    for attribute in ("tool", "spec", "fact", "limit_s", "open_command"):
        state = agent_refusal(tmp_path / attribute, raising(attribute))
        assert state == ("skipped", REFUSED + f"reading its {attribute} raised ValueError")


HOSTILE_SPEC = f"""
    class _Spec(__import__("collections.abc").abc.Mapping):
        def get(self, key, default=None):
            raise ValueError({MARK!r})

        def __getitem__(self, key):
            raise ValueError({MARK!r})

        def __iter__(self):
            raise ValueError({MARK!r})

        def __len__(self):
            raise ValueError({MARK!r})

    spec = _Spec()
"""
HOSTILE_TEXT = f"""
    class _Text(str):
        def __len__(self):
            raise ValueError({MARK!r})

        def replace(self, *args):
            raise ValueError({MARK!r})

    {{attribute}} = _Text("helper_agent")
"""


def test_an_agent_spec_that_raises_when_read_is_refused_without_its_text(tmp_path):
    state = agent_refusal(tmp_path, HOSTILE_SPEC)
    assert state == ("skipped", REFUSED + "its spec is not JSON data")


def test_an_agent_tool_or_fact_that_is_not_plain_text_is_refused_without_its_text(tmp_path):
    state = agent_refusal(tmp_path / "fact", HOSTILE_TEXT.format(attribute="fact"))
    assert state == ("skipped", REFUSED + "its fact must be text")
    state = agent_refusal(tmp_path / "tool", HOSTILE_TEXT.format(attribute="tool"))
    assert state == ("skipped", REFUSED + "its tool name must match [a-z][a-z0-9_]{0,63}")


def test_an_agent_spec_is_measured_with_the_name_filled_in(tmp_path):
    """the assistant's name is 3 characters longer than `{name}`: 600 push 3619 to 5419"""
    spec = {"description": "{name}" * 600}
    assert agent_refusal(tmp_path / "over", spec=spec) == (
        "skipped",
        REFUSED + "its spec is over 4000 characters as JSON",
    )
    # 4000 characters exactly once filled: 400 names of 9, 353 more, 47 of JSON around them
    filled_to_the_limit = {"description": "{name}" * 400 + "x" * 353, "args": AGENT_SPEC["args"]}
    make(tmp_path / "at", "demo", agent_code(spec=filled_to_the_limit))
    registry = run(tmp_path / "at", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")
    assert len(json.dumps(dict(registry.built_slots["agent"].spec))) == 4000


def test_an_agent_fact_is_measured_with_the_name_filled_in(tmp_path, monkeypatch):
    from speakrail import config

    monkeypatch.setattr(config, "CFG", dataclasses.replace(config.CFG, plugin_fact_max_chars=100))
    state = agent_refusal(tmp_path / "over", fact="{name}" * 12)
    assert state == ("skipped", REFUSED + "its fact is over 100 characters")
    make(tmp_path / "at", "demo", agent_code(fact="{name}" * 11 + "x"))
    registry = run(tmp_path / "at", {"demo": {"enabled": True}}, reserved=CORE_NAMES)
    assert states(registry)["demo"] == ("on", "")
    assert len(registry.built_slots["agent"].fact) == 100


def test_an_agent_whose_run_is_not_async_is_refused(tmp_path):
    extra = "    def run(self, job):\n        return {'answer': 'done'}\n"
    state = agent_refusal(tmp_path, extra)
    assert state == ("skipped", REFUSED + "its run must be async")


def test_an_agent_without_forget_is_refused(tmp_path):
    state = agent_refusal(tmp_path, "    forget = None\n")
    assert state == ("skipped", "provider of slot 'agent' lacks method(s): forget")


def test_a_folder_holding_only_bytecode_or_dot_entries_is_ignored_silently(tmp_path):
    """what a branch switch leaves behind: git removes the files, not the ignored cache"""
    (tmp_path / "gone" / "__pycache__").mkdir(parents=True)
    (tmp_path / "gone" / "__pycache__" / "x.pyc").write_bytes(b"")
    (tmp_path / "gone" / "tests" / "__pycache__").mkdir(parents=True)
    (tmp_path / "dots").mkdir()
    (tmp_path / "dots" / ".DS_Store").write_bytes(b"")
    manifests, statuses = plugins.discover([tmp_path])
    assert manifests == {} and statuses == []


def test_a_folder_with_real_files_but_no_manifest_is_still_reported(tmp_path):
    (tmp_path / "half" / "__pycache__").mkdir(parents=True)
    (tmp_path / "half" / "plugin.py").write_text("x = 1\n")
    _, statuses = plugins.discover([tmp_path])
    assert [(s.name, s.state) for s in statuses] == [("half", "skipped")]
    assert "plugin.toml" in statuses[0].reason


def test_an_empty_folder_and_one_with_a_real_subfolder_are_reported(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "sub" / "tests").mkdir(parents=True)
    (tmp_path / "sub" / "tests" / "t.py").write_text("")
    _, statuses = plugins.discover([tmp_path])
    assert sorted(s.name for s in statuses) == ["empty", "sub"]


def test_one_unreadable_plugin_folder_does_not_hide_the_others(tmp_path):
    import os

    if os.geteuid() == 0:
        pytest.skip("root reads any folder")
    make(tmp_path, "good")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "plugin.toml").write_text("x")
    locked.chmod(0)
    try:
        registry = run(tmp_path, {"good": {"enabled": True}})
    finally:
        locked.chmod(0o755)
    assert states(registry)["good"][0] == "on"
    assert registry.tool_names() == ["good_tool"]
    assert states(registry)["locked"][0] == "skipped"

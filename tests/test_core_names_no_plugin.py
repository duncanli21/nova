"""Core names no plugin: it asks for slots. The plugins are the folders under plugins/, so the
names come from there and nothing here lists them. Only the forms that refer to a plugin are
forbidden, never the bare name, which is an ordinary word (core says "GPU memory" and has a
"memory" mode). A tool a plugin registers, and a secret its manifest declares, are forbidden by
name as literals. The exceptions are the file
config_moves.py, whose tables of settings that moved into a plugin must say where each went, and
the tool catalog, which is training data: it keeps every trained tool name, a plugin's too."""

import ast
import re
import shutil
import tomllib
from pathlib import Path
from typing import TypeGuard

import pytest
from speakrail.harness.core_tools import CORE_TOOL_NAMES

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "nova_core" / "src" / "speakrail"
PLUGINS = ROOT / "plugins"
# The one file that tells the user where a moved setting went: all of it is exempt, and it holds
# nothing else.
EXEMPT_FILE = "config_moves.py"
# The trained tool catalog (training data, never edited): it names tools that are plugins' now.
CATALOG = "harness/data/tools_catalog.json"
# Tool names of another program, which happen to match a plugin's: Qwen Code's own built-in tools
# (`web_search` among them), which the coding agent's permission policy names. Only those names, in
# only that file.
FOREIGN_TOOLS = {"harness/qwen_code_tool.py": frozenset({"web_search"})}
# Core's own text files: its code, and the catalog, page scripts and markup that name tools too.
SCANNED_SUFFIXES = (".py", ".json", ".js", ".html")


def plugin_names(plugins: Path) -> dict[str, Path]:
    """{name: folder} of the plugins; a folder starting with `_` is a template, not a plugin"""
    return {
        tomllib.loads((folder / "plugin.toml").read_text(encoding="utf-8"))["name"]: folder
        for folder in sorted(plugins.iterdir())
        if folder.is_dir() and not folder.name.startswith("_") and (folder / "plugin.toml").exists()
    }


def declared_secrets(folder: Path) -> set[str]:
    """the secret names a plugin's manifest declares"""
    manifest = tomllib.loads((folder / "plugin.toml").read_text(encoding="utf-8"))
    return set(manifest.get("secrets", []))


def _string_constants(tree: ast.Module) -> dict[str, str]:
    """module-level `NAME = "text"` and `A, B = "a", "b"`"""
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            pairs = (
                zip(target.elts, node.value.elts, strict=False)
                if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                else [(target, node.value)]
            )
            for name, value in pairs:
                if (
                    isinstance(name, ast.Name)
                    and isinstance(value, ast.Constant)
                    and isinstance(value.value, str)
                ):
                    found[name.id] = value.value
    return found


def _is_plugin_tool(node: ast.AST) -> TypeGuard[ast.Call]:
    """a `plugin.tool(name, ...)` call"""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "tool"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "plugin"
        and bool(node.args)
    )


def _tool_wrappers(tree: ast.Module) -> set[str]:
    """module-level functions that pass their first parameter on as `plugin.tool`'s name (the
    self_improve plugin registers its tools through one, `@_tool("improve_yourself")`)"""
    found = set()
    for fn in tree.body:
        if not (isinstance(fn, ast.FunctionDef) and fn.args.args):
            continue
        first = fn.args.args[0].arg
        calls = [node for node in ast.walk(fn) if _is_plugin_tool(node)]
        if any(isinstance(c.args[0], ast.Name) and c.args[0].id == first for c in calls):
            found.add(fn.name)
    return found


def registered_tools(folder: Path) -> set[str]:
    """the tool names a plugin's `@plugin.tool(...)` decorators register: a string literal, or a
    module-level constant (the plugins here name their tools through constants), given straight
    or through a wrapper function of the same file"""
    trees = [ast.parse(p.read_text(encoding="utf-8")) for p in sorted(folder.rglob("*.py"))]
    constants = {k: v for tree in trees for k, v in _string_constants(tree).items()}
    tools = set()
    for tree in trees:
        wrappers = _tool_wrappers(tree)
        for node in ast.walk(tree):
            wrapped = (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in wrappers
                and node.args
            )
            if not (_is_plugin_tool(node) or wrapped):
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                tools.add(arg.value)
            elif isinstance(arg, ast.Name) and arg.id in constants:
                tools.add(constants[arg.id])
    return tools


def forbidden_forms(name: str, tools: set[str]) -> list[re.Pattern]:
    """the ways core text can refer to one plugin"""
    n = re.escape(name)
    env = re.escape(f"NOVA_PLUGIN_{name.upper().replace('-', '_')}_")

    def literal(text: str) -> str:
        return rf"""(["']){re.escape(text)}\1"""

    forms = [
        rf"nova_plugins\.{n}(?![\w])",
        rf"plugins/{n}(?![\w-])",
        rf"\[plugins\.{n}\]",
        rf"plugins\.{n}\]",
        rf"plugins\.{n}\.",
        env,
        *(literal(tool) for tool in sorted(tools)),
    ]
    return [re.compile(form) for form in forms]


def core_references(
    core: Path, plugins: Path, exempt_tools: frozenset[str] | set[str] = frozenset()
) -> list[str]:
    """`path:line` of every line in core that refers to a plugin, apart from the exemptions"""
    named = [
        (name, (registered_tools(folder) - set(exempt_tools)) | declared_secrets(folder))
        for name, folder in plugin_names(plugins).items()
    ]

    def patterns_for(skip: frozenset[str]) -> list[re.Pattern]:
        return [p for name, names in named for p in forbidden_forms(name, names - skip)]

    patterns = patterns_for(frozenset())
    found = []
    for path in sorted(p for p in core.rglob("*") if p.suffix in SCANNED_SUFFIXES):
        if path in (core / EXEMPT_FILE, core / CATALOG):
            continue
        foreign = FOREIGN_TOOLS.get(path.relative_to(core).as_posix())
        checks = patterns_for(foreign) if foreign else patterns
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(p.search(line) for p in checks):
                found.append(f"{path.relative_to(core)}:{number}")
    return found


def test_no_core_source_file_refers_to_a_plugin():
    # An ability still in core keeps its tool names there until it moves.
    assert core_references(CORE, PLUGINS, CORE_TOOL_NAMES) == []


def test_the_real_plugins_are_found_with_their_tools():
    names = plugin_names(PLUGINS)
    assert {"calendar", "home_assistant"} <= set(names)
    assert "_template" not in {folder.name for folder in names.values()}
    assert {"home_status", "home_control"} <= registered_tools(names["home_assistant"])
    assert registered_tools(names["self_improve"]) == {
        "improve_yourself",
        "improve_status",
        "improve_cancel",
        "improve_install",
        "improve_sort",
    }


class Tree:
    """a fake repo: plugins/memory with one tool named by a literal and one by a constant, a
    template folder, and core files that say nothing about it"""

    def __init__(self, root: Path):
        self.plugins, self.core = root / "plugins", root / "core"
        (self.plugins / "memory").mkdir(parents=True)
        (self.plugins / "memory" / "plugin.toml").write_text(
            'name = "memory"\nsecrets = ["MEMORY_TEST_KEY"]\n'
        )
        (self.plugins / "memory" / "plugin.py").write_text(
            'RECALL = "recall_note"\n'
            '@plugin.tool("remember_note", SPEC)\n'
            "def a(): ...\n"
            "@plugin.tool(RECALL, SPEC)\n"
            "def b(): ...\n"
        )
        (self.plugins / "_template").mkdir()
        (self.plugins / "_template" / "plugin.toml").write_text('name = "template"\n')
        self.core.mkdir()
        (self.core / "session.py").write_text('LABEL = "GPU memory"\nOTHER = "template"\n')
        (self.core / "config.py").write_text("x = 1\n")

    def refs(self, exempt=frozenset()):
        return core_references(self.core, self.plugins, exempt)


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path)


def test_a_clean_core_with_gpu_memory_and_a_template_name_passes(tree):
    assert tree.refs() == []


def test_a_bare_plugin_name_as_a_literal_in_session_py_is_an_ordinary_word(tree):
    (tree.core / "session.py").write_text('LABEL = "GPU memory"\nMODE = "memory"\n')
    assert tree.refs() == []
    (tree.core / "session.py").write_text("MODE = 'memory'\n")
    assert tree.refs() == []


def test_a_settings_path_into_a_plugin_is_found(tree):
    (tree.core / "session.py").write_text('KEY = "plugins.memory.enabled"\n')
    assert tree.refs() == ["session.py:1"]


def test_the_real_core_passes_with_plugins_named_like_ordinary_words(tmp_path):
    for name in ("memory", "hermes", "timers", "places", "system_check"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "plugin.toml").write_text(f'name = "{name}"\n')
    assert core_references(CORE, tmp_path, CORE_TOOL_NAMES) == []


@pytest.mark.parametrize(
    "line",
    [
        "from nova_plugins.memory import x",
        "path = home / 'plugins/memory'",
        "see [plugins.memory] in the file",
        "tables = 'plugins.memory]'",
        "key = 'plugins.memory.enabled'",
        "var = 'NOVA_PLUGIN_MEMORY_FILE'",
        'tool = "remember_note"',
        "tool = 'recall_note'",
        'key = secret("MEMORY_TEST_KEY")',
    ],
)
def test_each_form_that_refers_to_a_plugin_is_found(tree, line):
    (tree.core / "session.py").write_text(f"{line}\n")
    assert tree.refs() == ["session.py:1"]


@pytest.mark.parametrize(
    "line",
    [
        "# core keeps GPU memory free",
        "memory_mb = 1",
        "from .memory import x",
        'cfg["memory_file"]',
        "text = 'remember_notes_here'",
        "NOVA_PLUGIN_MEMORYBANK_X = 1",
        "# the memory plugin's MEMORY_TEST_KEY",
    ],
)
def test_other_uses_of_the_word_pass(tree, line):
    (tree.core / "session.py").write_text(f"{line}\n")
    assert tree.refs() == []


def test_a_name_with_a_dash_gives_its_variable_with_an_underscore(tmp_path):
    (tmp_path / "plugins" / "odd-name").mkdir(parents=True)
    (tmp_path / "plugins" / "odd-name" / "plugin.toml").write_text('name = "odd-name"\n')
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "a.py").write_text('v = "NOVA_PLUGIN_ODD_NAME_KEY"\n')
    assert core_references(tmp_path / "core", tmp_path / "plugins") == ["a.py:1"]


@pytest.mark.parametrize("name", ["data/tools_catalog.json", "web/live/live.js", "web/x.html"])
def test_a_tool_name_in_cores_catalog_scripts_or_markup_is_found(tree, name):
    path = tree.core / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"tools": {\n"remember_note": {}}}\n')
    assert tree.refs() == [f"{name}:2"]


def test_the_exempt_file_is_in_the_real_core():
    assert (CORE / EXEMPT_FILE).is_file()


def test_a_tool_still_in_core_is_not_found_by_its_name(tree):
    (tree.core / "session.py").write_text('tool = "remember_note"\nother = "recall_note"\n')
    assert tree.refs({"remember_note"}) == ["session.py:2"]


def test_a_plugin_name_elsewhere_in_config_py_is_found(tree):
    (tree.core / "config.py").write_text(
        'NOW = "[plugins.memory] key"\ndef other():\n    return "nova_plugins.memory"\n'
    )
    assert tree.refs() == ["config.py:1", "config.py:3"]


def test_config_moves_py_is_exempt_as_a_whole(tree):
    (tree.core / "config_moves.py").write_text(
        'NOW = "[plugins.memory] url"\n'
        "def moved_variables_notice():\n"
        "    return f\"{NOW} is in the memory plugin: 'memory'\"\n"
        'OTHER = "nova_plugins.memory"\n'
    )
    assert tree.refs() == []


def test_only_config_moves_py_at_the_top_of_core_has_the_exemption(tree):
    sub = tree.core / "harness"
    sub.mkdir()
    (sub / "config_moves.py").write_text('NOW = "[plugins.memory] key"\n')
    assert tree.refs() == ["harness/config_moves.py:1"]


def test_the_tool_catalog_is_exempt_as_training_data(tree):
    path = tree.core / CATALOG
    path.parent.mkdir(parents=True)
    path.write_text('{"tools": {\n"remember_note": {}}}\n')
    assert tree.refs() == []
    assert (CORE / CATALOG).is_file()


@pytest.mark.parametrize("tool", ["web_search", "improve_yourself"])
def test_a_plugin_tool_name_planted_in_the_real_session_py_is_found(tmp_path, tool):
    """the real core with the real plugins: a quoted "web_search" (the web_search plugin's tool) or
    "improve_yourself" (the self_improve plugin's, registered through a wrapper) added to
    session.py is found there and nowhere else"""
    core = tmp_path / "speakrail"
    shutil.copytree(CORE, core, ignore=shutil.ignore_patterns("__pycache__"))
    session = core / "harness" / "session.py"
    lines = session.read_text(encoding="utf-8").splitlines()
    session.write_text("\n".join([*lines, f'PLANTED = "{tool}"']) + "\n", encoding="utf-8")
    assert core_references(core, PLUGINS, CORE_TOOL_NAMES) == [
        f"harness/session.py:{len(lines) + 1}"
    ]

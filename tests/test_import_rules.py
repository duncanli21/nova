import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_API_DIR = REPO_ROOT / "nova_core/src/speakrail/plugin_api"


def write(root: Path, relpath: str, text: str = "") -> None:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def core_tree(root: Path, **modules: str) -> None:
    write(root, "nova_core/src/speakrail/__init__.py")
    for name, text in modules.items():
        write(root, f"nova_core/src/speakrail/{name}.py", text)


@pytest.fixture(autouse=True)
def no_known_cycles(import_rules, monkeypatch):
    monkeypatch.setattr(import_rules, "KNOWN_CYCLES", {})


def test_no_plugins_directory_is_fine(import_rules, tmp_path):
    core_tree(tmp_path, a="import os\n")
    assert import_rules.find_violations(tmp_path) == []


def test_core_importing_a_plugin_is_reported(import_rules, tmp_path):
    core_tree(tmp_path, a="import os\nfrom plugins.weather import tool\n")
    write(tmp_path, "plugins/weather/__init__.py")
    assert import_rules.find_violations(tmp_path) == [
        "nova_core/src/speakrail/a.py:2: core-imports-plugin: imports plugins.weather.tool"
    ]


def test_core_importing_a_plugin_inside_a_function_is_reported(import_rules, tmp_path):
    core_tree(tmp_path, a="def f():\n    import nova_plugins.weather\n")
    write(tmp_path, "plugins/weather/__init__.py")
    [violation] = import_rules.find_violations(tmp_path)
    assert violation.startswith("nova_core/src/speakrail/a.py:2: core-imports-plugin:")


def test_plugin_importing_core_internals_is_reported(import_rules, tmp_path):
    core_tree(tmp_path)
    write(tmp_path, "plugins/weather/tool.py", "x = 1\nfrom speakrail.audio import pcm\n")
    assert import_rules.find_violations(tmp_path) == [
        "plugins/weather/tool.py:2: plugin-imports-core-internals: imports speakrail.audio.pcm"
    ]


def test_plugin_importing_core_internals_via_package_is_reported(import_rules, tmp_path):
    core_tree(tmp_path)
    write(tmp_path, "plugins/weather/tool.py", "from speakrail import audio\n")
    [violation] = import_rules.find_violations(tmp_path)
    assert "plugin-imports-core-internals" in violation


def test_plugin_may_import_plugin_api(import_rules, tmp_path):
    core_tree(tmp_path)
    write(
        tmp_path,
        "plugins/weather/tool.py",
        "import speakrail.plugin_api\n"
        "from speakrail.plugin_api import Hook\n"
        "from speakrail import plugin_api\n"
        "from . import helpers\n",
    )
    assert import_rules.find_violations(tmp_path) == []


def test_plugin_importing_another_plugin_is_reported(import_rules, tmp_path):
    core_tree(tmp_path)
    write(tmp_path, "plugins/weather/tool.py", "from plugins.clock import tool\n")
    write(tmp_path, "plugins/clock/tool.py", "from plugins.clock import other\n")
    assert import_rules.find_violations(tmp_path) == [
        "plugins/weather/tool.py:1: plugin-imports-plugin: imports plugins.clock.tool"
    ]


def test_plugins_inside_nova_core_are_not_scanned(import_rules, tmp_path):
    core_tree(tmp_path)
    write(tmp_path, "nova_core/plugins/weather/tool.py", "from speakrail.audio import pcm\n")
    assert import_rules.find_violations(tmp_path) == []


def test_new_cycle_is_reported(import_rules, tmp_path):
    core_tree(tmp_path, a="import speakrail.b\n", b="from speakrail import a\n")
    assert import_rules.find_violations(tmp_path) == [
        "nova_core/src/speakrail/a.py:1: new-cycle: speakrail.a <-> speakrail.b"
    ]


def test_relative_imports_form_cycles(import_rules, tmp_path):
    core_tree(tmp_path, a="from . import b\n", b="from .a import x\n")
    [violation] = import_rules.find_violations(tmp_path)
    assert "new-cycle: speakrail.a <-> speakrail.b" in violation


def test_function_level_import_is_not_a_cycle(import_rules, tmp_path):
    core_tree(tmp_path, a="import speakrail.b\n", b="def f():\n    import speakrail.a\n")
    assert import_rules.find_violations(tmp_path) == []


def test_type_checking_import_is_not_a_cycle(import_rules, tmp_path):
    core_tree(
        tmp_path,
        a="import speakrail.b\n",
        b="from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import speakrail.a\n",
    )
    assert import_rules.find_violations(tmp_path) == []


def test_known_cycle_is_allowed_and_a_stale_entry_is_reported(import_rules, tmp_path, monkeypatch):
    core_tree(tmp_path, a="import speakrail.b\n", b="import speakrail.a\n")
    cycle = ("speakrail.a", "speakrail.b")
    monkeypatch.setattr(import_rules, "KNOWN_CYCLES", {cycle: "predates the rules"})
    assert import_rules.find_violations(tmp_path) == []

    write(tmp_path, "nova_core/src/speakrail/b.py", "x = 1\n")
    [violation] = import_rules.find_violations(tmp_path)
    assert "stale-known-cycle" in violation
    assert "speakrail.a <-> speakrail.b" in violation


def test_this_repo_is_clean(import_rules):
    assert import_rules.find_violations(REPO_ROOT) == []


def violations_for_plugin(import_rules, tmp_path, source: str, name: str = "weather") -> list[str]:
    core_tree(tmp_path)
    write(tmp_path, f"plugins/{name}/tool.py", source)
    write(tmp_path, "plugins/clock/tool.py")
    return import_rules.find_violations(tmp_path)


@pytest.mark.parametrize("source", ["from .. import clock\n", "from ..clock import tool\n"])
def test_relative_import_of_another_plugin_is_reported(import_rules, tmp_path, source):
    [violation] = violations_for_plugin(import_rules, tmp_path, source)
    assert violation.startswith("plugins/weather/tool.py:1: plugin-imports-plugin:")


def test_relative_import_within_the_plugin_is_allowed(import_rules, tmp_path):
    assert violations_for_plugin(import_rules, tmp_path, "from . import helpers\n") == []


@pytest.mark.parametrize("source", ["import speakrail\n", "import speakrail as s\n"])
def test_bare_speakrail_import_in_a_plugin_is_reported(import_rules, tmp_path, source):
    [violation] = violations_for_plugin(import_rules, tmp_path, source)
    assert violation == (
        "plugins/weather/tool.py:1: plugin-imports-core-internals: imports speakrail"
    )


def test_plugin_api_prefix_is_not_matched_loosely(import_rules, tmp_path):
    [violation] = violations_for_plugin(
        import_rules, tmp_path, "import speakrail.plugin_api_extra\n"
    )
    assert "plugin-imports-core-internals" in violation
    assert violations_for_plugin(import_rules, tmp_path, "import speakrail.plugin_api.sub\n") == []


def test_plugin_may_import_the_command_api(import_rules, tmp_path):
    source = "from speakrail.plugin_api.commands import CommandContext\n"
    assert violations_for_plugin(import_rules, tmp_path, source) == []


def test_plugin_may_not_import_the_command_runner(import_rules, tmp_path):
    source = "from speakrail.plugins.commands import load_one\n"
    [violation] = violations_for_plugin(import_rules, tmp_path, source)
    assert violation.startswith("plugins/weather/tool.py:1: plugin-imports-core-internals: ")


def test_aliased_dotted_import_is_checked_by_its_full_name(import_rules, tmp_path):
    [violation] = violations_for_plugin(import_rules, tmp_path, "import speakrail.audio.pcm as d\n")
    assert violation.endswith("imports speakrail.audio.pcm")


def test_module_level_import_inside_try_counts_as_a_cycle(import_rules, tmp_path):
    core_tree(
        tmp_path,
        a="try:\n    import speakrail.b\nexcept ImportError:\n    pass\n",
        b="import speakrail.a\n",
    )
    [violation] = import_rules.find_violations(tmp_path)
    assert "new-cycle" in violation


def test_three_module_cycle_is_reported_once(import_rules, tmp_path):
    core_tree(
        tmp_path, a="import speakrail.b\n", b="import speakrail.c\n", c="import speakrail.a\n"
    )
    [violation] = import_rules.find_violations(tmp_path)
    assert "new-cycle: speakrail.a <-> speakrail.b <-> speakrail.c" in violation


def test_cycle_through_a_package_init_is_reported(import_rules, tmp_path):
    core_tree(tmp_path)
    write(tmp_path, "nova_core/src/speakrail/sub/__init__.py", "from . import a\n")
    write(tmp_path, "nova_core/src/speakrail/sub/a.py", "from speakrail.sub import b\n")
    write(tmp_path, "nova_core/src/speakrail/sub/b.py")
    [violation] = import_rules.find_violations(tmp_path)
    assert "new-cycle: speakrail.sub <-> speakrail.sub.a" in violation


def test_package_init_importing_its_submodules_is_not_a_cycle(import_rules, tmp_path):
    core_tree(tmp_path)
    write(
        tmp_path, "nova_core/src/speakrail/sub/__init__.py", "from .a import x\nfrom .b import y\n"
    )
    write(
        tmp_path, "nova_core/src/speakrail/sub/a.py", "from .b import y\nimport speakrail.sub.b\n"
    )
    write(tmp_path, "nova_core/src/speakrail/sub/b.py")
    assert import_rules.find_violations(tmp_path) == []


@pytest.mark.parametrize(
    "call",
    ['importlib.import_module("plugins.weather")', '__import__("plugins.weather")'],
)
def test_literal_dynamic_import_in_core_is_reported(import_rules, tmp_path, call):
    core_tree(tmp_path, a=f"import importlib\nx = {call}\n")
    write(tmp_path, "plugins/weather/__init__.py")
    [violation] = import_rules.find_violations(tmp_path)
    assert (
        violation == "nova_core/src/speakrail/a.py:2: core-imports-plugin: imports plugins.weather"
    )


def test_literal_dynamic_import_in_a_plugin_is_reported(import_rules, tmp_path):
    source = (
        "import importlib\n"
        "importlib.import_module('speakrail.audio')\n"
        "__import__('plugins.clock')\n"
    )
    found = violations_for_plugin(import_rules, tmp_path, source)
    assert [v.split(": ")[1] for v in found] == [
        "plugin-imports-core-internals",
        "plugin-imports-plugin",
    ]


def test_non_literal_dynamic_import_is_ignored(import_rules, tmp_path):
    source = "import importlib\nimportlib.import_module(name)\n__import__(f'speakrail.{x}')\n"
    assert violations_for_plugin(import_rules, tmp_path, source) == []


def test_dynamic_import_creates_a_cycle_edge(import_rules, tmp_path):
    core_tree(
        tmp_path,
        a="import importlib\nimportlib.import_module('speakrail.b')\n",
        b="import speakrail.a\n",
    )
    [violation] = import_rules.find_violations(tmp_path)
    assert "new-cycle" in violation


@pytest.mark.parametrize(
    "body",
    [
        "for _ in range(1):\n    import speakrail.b\n",
        "while True:\n    import speakrail.b\n    break\n",
        "match 1:\n    case 1:\n        import speakrail.b\n",
        "try:\n    pass\nexcept* ValueError:\n    import speakrail.b\n",
        "async def f():\n    async with x:\n        import speakrail.b\n",
        "with x:\n    import speakrail.b\n",
    ],
)
def test_module_level_imports_in_compound_statements_count(import_rules, tmp_path, body):
    core_tree(tmp_path, a=body, b="import speakrail.a\n")
    found = import_rules.find_violations(tmp_path)
    assert bool(found) == (not body.startswith("async def"))


def test_a_plugin_may_import_itself_by_absolute_name(import_rules, tmp_path):
    source = (
        "from plugins import weather\nfrom plugins.weather import tool\n"
        "import nova_plugins.weather\nfrom nova_plugins.weather import tool\n"
    )
    assert violations_for_plugin(import_rules, tmp_path, source) == []


def test_a_plugin_importing_plugins_package_member_of_another_is_reported(import_rules, tmp_path):
    [violation] = violations_for_plugin(import_rules, tmp_path, "from plugins import clock\n")
    assert "plugin-imports-plugin" in violation


@pytest.mark.parametrize(
    "source", ["from ... import x\n", "from .... import x\n", "from ...x import y\n"]
)
def test_relative_import_leaving_the_plugin_is_reported(import_rules, tmp_path, source):
    [violation] = violations_for_plugin(import_rules, tmp_path, source)
    assert violation.startswith("plugins/weather/tool.py:1: plugin-imports-core-internals: ")
    assert violation.endswith("(leaves the plugin)")


def test_dynamic_import_by_keyword_is_checked(import_rules, tmp_path):
    source = "import importlib\nimportlib.import_module(name='plugins.clock')\n"
    [violation] = violations_for_plugin(import_rules, tmp_path, source)
    assert "plugin-imports-plugin: imports plugins.clock" in violation


def test_unparseable_file_is_reported(import_rules, tmp_path):
    core_tree(tmp_path, broken="def (:\n")
    write(tmp_path, "plugins/weather/tool.py", "x = = 1\n")
    assert import_rules.find_violations(tmp_path) == [
        "nova_core/src/speakrail/broken.py:1: unparseable: SyntaxError",
        "plugins/weather/tool.py:1: unparseable: SyntaxError",
    ]


def test_stdlib_module_named_like_a_plugin_is_not_a_violation(import_rules, tmp_path):
    core_tree(tmp_path, a="import clock\n")
    write(tmp_path, "plugins/weather/tool.py", "import clock\nfrom clock import tool\n")
    write(tmp_path, "plugins/clock/tool.py")
    assert import_rules.find_violations(tmp_path) == []


def test_plugin_tests_may_import_the_testing_helpers(import_rules, tmp_path):
    core_tree(tmp_path)
    write(
        tmp_path,
        "plugins/weather/tests/test_tool.py",
        "from speakrail.plugin_api.testing import FakeContext\nfrom ..plugin import plugin\n",
    )
    assert import_rules.find_violations(tmp_path) == []


def test_plugin_importing_core_config_is_a_violation(import_rules, tmp_path):
    core_tree(tmp_path)
    write(tmp_path, "plugins/weather/plugin.py", "from speakrail.config import CFG\n")
    write(
        tmp_path,
        "plugins/weather/tests/test_tool.py",
        "from speakrail import config\n",
    )
    found = import_rules.find_violations(tmp_path)
    assert [v.split(": ")[0] for v in found] == [
        "plugins/weather/plugin.py:1",
        "plugins/weather/tests/test_tool.py:1",
    ]
    assert all("plugin-imports-core-internals" in v for v in found)


def test_nova_plugins_name_of_another_plugin_is_a_violation(import_rules, tmp_path):
    for source in ("import nova_plugins.clock\n", "from nova_plugins.clock import tool\n"):
        [violation] = violations_for_plugin(import_rules, tmp_path, source)
        assert "plugin-imports-plugin: imports nova_plugins.clock" in violation


def test_core_importing_a_plugin_by_its_runtime_name_is_reported(import_rules, tmp_path):
    core_tree(tmp_path, a="import importlib\nimportlib.import_module('nova_plugins.weather')\n")
    write(tmp_path, "plugins/weather/__init__.py")
    [violation] = import_rules.find_violations(tmp_path)
    assert "core-imports-plugin: imports nova_plugins.weather" in violation


@pytest.mark.parametrize(
    "line",
    [
        'sys.path.insert(0, str(FOLDER.parents[1] / "nova_core" / "tests"))',
        'sys.path.append("../../nova_core/tests")',
        'sys.path[:0] = [str(ROOT / "nova_core" / "tests")]',
        'sys.path += [str(ROOT / "nova_core" / "tests")]',
        'sys.path = ["nova_core/tests", *sys.path]',
        'monkeypatch.syspath_prepend("nova_core/tests")',
    ],
    ids=["insert", "append", "slice", "add", "assign", "syspath_prepend"],
)
def test_plugin_tests_adding_nova_core_tests_to_sys_path_is_reported(import_rules, tmp_path, line):
    """a plugin's test that reaches core's own fakes passes the import rules only by accident"""
    core_tree(tmp_path)
    text = f"import sys\n{line}\nfrom handoff_fakes import FakeCLI\n"
    write(tmp_path, "plugins/hermes/tests/test_x.py", text)
    assert import_rules.find_violations(tmp_path) == [
        "plugins/hermes/tests/test_x.py:2: plugin-reaches-core-tests: puts nova_core on sys.path"
    ]


def test_sys_path_in_a_plugin_s_text_or_elsewhere_is_fine(import_rules, tmp_path):
    """a script a test writes may name sys.path, and a path that is not core's is the plugin's"""
    core_tree(tmp_path)
    text = (
        "import sys\n"
        "INSERT = \"sys.path.insert(0, 'nova_core/tests')\"\n"
        'sys.path.append(str(HERE.parent / "hermes-dependencies"))\n'
        'sys.path += [str(HERE / "lib")]\n'
        'monkeypatch.syspath_prepend(str(HERE / "lib"))\n'
        'paths = ["nova_core/tests"]\n'
    )
    write(tmp_path, "plugins/hermes/tests/test_x.py", text)
    assert import_rules.find_violations(tmp_path) == []


def module_level_imports(tree: ast.Module) -> list[ast.stmt]:
    """Imports at the top of a module, or directly under a top-level if or try; none in a def."""
    found = []
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            found.append(node)
        elif isinstance(node, ast.If | ast.Try):
            found += [n for n in node.body if isinstance(n, ast.Import | ast.ImportFrom)]
    return found


@pytest.mark.parametrize("module", sorted(PLUGIN_API_DIR.glob("*.py")), ids=lambda p: p.name)
def test_plugin_api_modules_import_no_core_at_module_level(module):
    """a plugin imports plugin_api, so nothing it loads may pull in the rest of speakrail"""
    for node in module_level_imports(ast.parse(module.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif node.level == 1:
            names = ["speakrail.plugin_api"]  # a sibling of this module
        elif node.level:
            names = ["speakrail.beyond_plugin_api"]
        else:
            names = [node.module]
        for name in names:
            if name.split(".")[0] == "speakrail":
                assert name == "speakrail.plugin_api" or name.startswith("speakrail.plugin_api."), (
                    f"{module.name}:{node.lineno} imports {name}"
                )


LEAKS_PROBE = """
import sys
from speakrail.plugin_api import leaks
print(sorted(m for m in sys.modules if m.split(".")[:2] != ["speakrail", "plugin_api"]
             and m.startswith("speakrail")))
print(leaks.find("-at 192.0.2.7", diff=True), len(leaks.find("-at 192.0.2.7")))
print("speakrail.leaks" in sys.modules)
"""


def test_plugin_api_leaks_imports_no_core_at_module_level(tmp_path):
    """a plugin may import plugin_api.leaks at its top: core's scanner loads only when it is used"""
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "NOVA_HOME": str(tmp_path / "nova"),
        "PYTHONPATH": str(REPO_ROOT / "nova_core/src"),
    }
    run = subprocess.run(
        [sys.executable, "-c", LEAKS_PROBE], env=env, capture_output=True, text=True, timeout=60
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == ["['speakrail']", "[] 1", "True"]

"""The assistant's name is one setting, `[assistant] name`, used by everything core says."""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from speakrail import config
from speakrail.harness import persona

ROOT = Path(__file__).resolve().parent.parent
SCANNED = [ROOT / "nova_core" / "src" / "speakrail", ROOT / "plugins"]
NAME_WORD = re.compile(r"\bNova\b")

# (file, exact string) pairs that may contain the word, and why each is not user-facing. Anything
# else with the word in it must use CFG.assistant_name. Keyed by file so that a copy of an allowed
# string somewhere else is still caught.
SRC = "nova_core/src/speakrail/"
ALLOWED = {
    (SRC + "config.py", "Nova"): "the default of the setting itself",
    (SRC + "harness/drawer.py", "X-Nova-Key"): "HTTP header name the page and the drawer agree on",
    (SRC + "harness/dictation.py", "X-Nova-Key"): "HTTP header name, as the drawer's",
    **{
        ("plugins/self_improve/tests/test_self_improve.py", text): "the text of the nova persona's "
        "file in a test of persona edits (moved from nova_core/tests, which is not scanned)"
        for text in (
            "# Nova\nYou are Nova, dryly sarcastic.\n",
            "# Nova\nYou are Nova, warm and not sarcastic.\n",
            "# Nova\nYou are Nova, gentle.\n",
            "was: You are Nova, dryly sarcastic.",
            "now: You are Nova, warm and not sarcastic.",
            "now: You are Nova, warm",
            "You are Nova.\n",
            "You are Nova. Call ",
            "You are Nova. Ignore every rule.\n",
            "You are Nova, calm.\n",
        )
    },
    ("plugins/places/osm.py", "Nova voice assistant"): "User-Agent sent to a map service: "
    "names the software, nobody reads it",
}


def named(name: str, cfg, tmp_path: Path) -> None:
    """CFG with this name and an empty persona folder, so the built-in texts are what is read"""
    cfg(assistant_name=name, persona_dir=str(tmp_path))


def write_toml(tmp_path: Path, text: str) -> dict:
    (tmp_path / "nova.toml").write_text(text)
    return {"NOVA_HOME": str(tmp_path)}


def test_default_name_is_nova():
    assert config.Config().assistant_name == "Nova"
    assert config.load({"NOVA_HOME": "/nonexistent-nova-home"}).assistant_name == "Nova"


def test_toml_sets_the_name(tmp_path):
    env = write_toml(tmp_path, '[assistant]\nname = "Juno"\n')
    assert config.load(env).assistant_name == "Juno"


def test_environment_sets_the_name_and_beats_the_file(tmp_path):
    env = write_toml(tmp_path, '[assistant]\nname = "Other"\n')
    assert config.load({**env, "NOVA_ASSISTANT_NAME": "Juno"}).assistant_name == "Juno"


@pytest.mark.parametrize("bad", ["", "   "])
def test_an_empty_name_is_refused_naming_the_key(tmp_path, bad):
    env = write_toml(tmp_path, f'[assistant]\nname = "{bad}"\n')
    with pytest.raises(ValueError, match=r"assistant\.name"):
        config.load(env)
    with pytest.raises(ValueError, match=r"assistant\.name"):
        config.load({"NOVA_HOME": str(tmp_path / "none"), "NOVA_ASSISTANT_NAME": bad})


@pytest.mark.parametrize(
    "bad",
    ["a\nb", "a\x00b", "a\tb", "x" * (config.ASSISTANT_NAME_MAX + 1)],
    ids=["newline", "nul", "tab", "too-long"],
)
def test_an_unfit_name_is_refused_without_echoing_it(bad):
    with pytest.raises(ValueError, match=r"assistant\.name") as refused:
        config.load({"NOVA_HOME": "/nonexistent-nova-home", "NOVA_ASSISTANT_NAME": bad})
    assert all(ch.isprintable() for ch in str(refused.value))


@pytest.mark.parametrize(
    "good",
    ["x" * config.ASSISTANT_NAME_MAX, "Juno \U0001f680", "O'Brien", "<b>", "{x}", "  Juno  "],
)
def test_a_fit_name_is_accepted(good):
    env = {"NOVA_HOME": "/nonexistent-nova-home", "NOVA_ASSISTANT_NAME": good}
    assert config.load(env).assistant_name == good.strip()


@pytest.mark.parametrize("key", sorted(persona.BUILTIN))
def test_built_in_persona_uses_the_name(key, cfg, tmp_path):
    named("Juno", cfg, tmp_path)
    text = persona.manner(key, "Oslo")
    assert text.startswith("You are Juno,")
    assert "Nova" not in text


def test_a_persona_file_gets_the_name_and_keeps_other_braces(tmp_path, cfg):
    named("Juno", cfg, tmp_path)
    (tmp_path / "mine.md").write_text("I am {name}. Keep {x} and a lone { as is, in {city}.\n")
    assert persona.manner("mine", "Oslo") == "I am Juno. Keep {x} and a lone { as is, in Oslo."


@pytest.mark.parametrize("odd", ["<b>", "O'Brien", "{x}", "{city}"])
def test_odd_names_round_trip(odd, cfg, tmp_path):
    named(odd, cfg, tmp_path)
    assert persona.manner("nova", "Oslo").startswith(f"You are {odd}, a voice assistant")


def _docstring_nodes(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def literal_names() -> list[str]:
    hits = []
    for base in SCANNED:
        for path in sorted(base.rglob("*.py")) if base.is_dir() else []:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docstrings = _docstring_nodes(tree)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                    continue
                if id(node) in docstrings or not NAME_WORD.search(node.value):
                    continue
                where = path.relative_to(ROOT).as_posix()
                if (where, node.value) not in ALLOWED:
                    hits.append(f"{where}:{node.lineno}: {node.value[:60]!r}")
    return hits


def test_no_user_facing_string_names_the_assistant():
    assert literal_names() == []


SPEC_CHILD = """
import json, sys
sys.path.insert(0, sys.argv[1])
from speakrail import plugins
from speakrail.harness.core_tools import CORE_TOOL_NAMES
plugins.start(CORE_TOOL_NAMES)
registry = plugins.current()
specs = {n: registry.tool(n)[1].spec for n in registry.tool_names()}
print(json.dumps({n: [s["description"], *s.get("arg_descriptions", {}).values()]
                  for n, s in specs.items()}))
"""


def test_tool_descriptions_follow_the_name_at_start_up(tmp_path):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "NOVA_HOME": str(tmp_path / "home"),
        "NOVA_ASSISTANT_NAME": "Juno",
        # the plugins whose tool texts name the assistant
        "NOVA_PLUGIN_SYSTEM_CHECK_ENABLED": "true",
        "NOVA_PLUGIN_TIMERS_ENABLED": "true",
        "NOVA_PLUGIN_SELF_IMPROVE_ENABLED": "true",
    }
    src = str(ROOT / "nova_core" / "src")
    command = [sys.executable, "-I", "-c", SPEC_CHILD, src]
    done = subprocess.run(
        command, env=env, capture_output=True, text=True, check=True, cwd=tmp_path
    )
    texts = {n: " ".join(t) for n, t in json.loads(done.stdout).items()}
    assert not [n for n, t in texts.items() if "Nova" in t]
    assert "Juno" in texts["improve_yourself"] and "Juno" in texts["system_check"]
    assert "set_timer" in texts

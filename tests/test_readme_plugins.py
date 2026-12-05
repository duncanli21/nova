"""The README's table of the plugins that ship with the clone says what each manifest says: what
the plugin does, what it contacts, whether it uses a hosted model and the names of its secrets."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
HEADER = "| Plugin | What it does | What it contacts | Hosted model | Secrets |"


def manifests() -> dict[str, dict]:
    """{name: manifest} of every plugin in plugins/; a folder starting with `_` is the template"""
    found = {}
    for path in sorted((ROOT / "plugins").glob("[!_]*/plugin.toml")):
        manifest = tomllib.loads(path.read_text(encoding="utf-8"))
        found[manifest["name"]] = manifest
    return found


def row(manifest: dict) -> list[str]:
    """the cells the README's row for this plugin must hold"""
    return [
        f"`{manifest['name']}`",
        manifest["description"],
        "; ".join(manifest["contacts"]) or "nothing",
        "yes" if manifest["hosted_model"] else "no",
        ", ".join(f"`{secret}`" for secret in manifest["secrets"]) or "none",
    ]


def table() -> dict[str, list[str]]:
    """{plugin cell: cells} of the README's plugin table"""
    lines = README.read_text(encoding="utf-8").splitlines()
    start = lines.index(HEADER) + 2
    rows = {}
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip("|").split(" | ")]
        rows[cells[0]] = cells
    return rows


def test_the_readme_lists_every_shipped_plugin_as_its_manifest_says():
    expected = {f"`{name}`": row(manifest) for name, manifest in manifests().items()}
    assert table() == expected


def test_these_plugins_ship():
    assert set(manifests()) == {
        "calendar",
        "claude_code",
        "fireworks",
        "home_assistant",
        "hermes",
        "memory",
        "timers",
        "system_check",
        "places",
        "web_search",
        "self_improve",
        "go_away",
        "persona_switch",
        "voice_switch",
        "obsidian",
        "voice_moods",
        "thinking_sounds",
        "tailscale",
        "weather",
        "media",
    }

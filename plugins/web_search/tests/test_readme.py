"""What the web_search README promises an owner who searched before it was a plugin."""

import re
import tomllib
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
README = (FOLDER / "README.md").read_text(encoding="utf-8")
OLD_VARIABLES = [
    "SEARCH",
    "SEARXNG_URL",
    "SPEAKRAIL_SEARCH_ENGINES",
    "SPEAKRAIL_FIRECRAWL_URL",
    "SPEAKRAIL_FIRECRAWL_DEADLINE_S",
    "SPEAKRAIL_SEARCH_BUDGET_S",
    "SPEAKRAIL_SEARCH_DEMOTE_MIN",
    "SPEAKRAIL_KEYLESS_VENDORS",
    "SPEAKRAIL_KEYLESS_TIMEOUT_S",
    "SPEAKRAIL_SEARCH_DIG",
]


def test_the_cut_over_is_the_first_numbered_step():
    first = re.search(r"^1\. .*?(?=\n\n|\n2\. )", README, re.M | re.S)
    assert first, "no numbered step"
    step = " ".join(first.group(0).split())
    assert step.startswith("1. Add ") and "enabled = true" in step
    assert README.index(first.group(0)) < README.index("## What it contacts")


def test_every_old_variable_and_every_setting_is_named():
    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    assert [name for name in OLD_VARIABLES if f"`{name}`" not in README] == []
    assert [key for key in config if f"`{key}`" not in README] == []


def test_every_contact_is_named():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    hosts = ["search.parallel.ai", "mcp.exa.ai", "api.keenable.ai", "google.serper.dev"]
    hosts.append("api.search.brave.com")
    assert [
        h for h in hosts if h not in README or not any(h in c for c in manifest["contacts"])
    ] == []

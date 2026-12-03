"""What the self-improvement worker is told: the file map names paths that exist, from the repo
root, and the prompt names every area the gate refuses and no path of this machine."""

import re
from pathlib import Path

from speakrail.plugin_api import leaks

ROOT = Path(__file__).resolve().parents[3]
PROMPT = Path(__file__).resolve().parents[1] / "PROMPT.md"

# the plugin's worker and gate modules, set for each test by conftest.py (MODULES)
W = G = None

# each pattern the gate refuses -> the words (backticked in the prompt) that name its area
AREAS = {
    r"^plugins/self_improve/": ["plugins/self_improve/"],
    r"^plugins/hermes/(code|launch|sessions)\.py$": [
        "plugins/hermes/code.py",
        "plugins/hermes/launch.py",
        "plugins/hermes/sessions.py",
    ],
    r"^nova_core/src/speakrail/(leaks|config|nova_config|config_moves)\.py$": [
        "leaks.py",
        "config.py",
        "nova_config.py",
        "config_moves.py",
    ],
    r"^nova_core/src/speakrail/plugin_api/": ["nova_core/src/speakrail/plugin_api/"],
    r"^nova_core/src/speakrail/plugins/(loader|runtime|code_jobs|commands)\.py$": [
        "loader.py",
        "runtime.py",
        "code_jobs.py",
        "commands.py",
    ],
    r"^nova_core/src/speakrail/harness/access\.py$": ["harness/access.py"],
    r"^scripts/": ["scripts/"],
    r"^\.githooks/": [".githooks/"],
    r"^config/": ["config/"],
    r"(^|/)configs/": ["configs/"],
    r"(^|/)pyproject\.toml$": ["pyproject.toml"],
    r"(^|/)conftest\.py$": ["conftest.py"],
    r"(^|/)(pytest\.ini|tox\.ini|setup\.cfg|\.?ruff\.toml)$": [
        "pytest.ini",
        "tox.ini",
        "setup.cfg",
        "ruff.toml",
        ".ruff.toml",
    ],
    r"^nova_core/src/speakrail/(installer|lifecycle|supervisor|resolver|containers|hardware|host"
    r"|service|run|benchmark|manifest|doctor|verify)\.py$": [
        f"{n}.py"
        for n in (
            "installer",
            "lifecycle",
            "supervisor",
            "resolver",
            "containers",
            "hardware",
            "host",
            "service",
            "run",
            "benchmark",
            "manifest",
            "doctor",
            "verify",
        )
    ],
    r"^nova_core/src/speakrail/(gateway|contracts)/": ["gateway/", "contracts/"],
    r"^nova_core/install\.sh$": ["nova_core/install.sh"],
    r"\.(gguf|vxth|safetensors)$": [".gguf", ".vxth", ".safetensors"],
    r"(^|/)\.env": [".env"],
    r"(^|/)speakrail\.env": ["speakrail.env"],
    r"(^|/)\.git(/|$)": [".git"],
    r"(^|/)\.persona/": [".persona/"],
}


def test_filemap_paths_exist_from_the_repo_root():
    entries = [ln for ln in W.FILEMAP.splitlines() if ln.startswith("- ")]
    paths = [m.group(1) if (m := re.match(r"- `([^`]+)`", ln)) else ln for ln in entries]
    assert entries and [p for p in paths if "<" not in p and not (ROOT / p).exists()] == []


def test_prompt_names_every_forbidden_area():
    assert set(AREAS) == set(G.FORBIDDEN_PATTERNS)
    text = PROMPT.read_text()
    assert [w for words in AREAS.values() for w in words if f"`{w}`" not in text] == []


def test_prompt_names_no_machine_path():
    text = PROMPT.read_text()
    assert leaks.find(text) == []
    assert re.findall(r"(?:^|[\s`(\"'])(?:/|~/?)\w\S*", text) == []
    assert "amd-port" not in text and "amd-port" not in W.FILEMAP

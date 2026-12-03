"""Moved from nova_core/tests/test_system_check_description.py: names and assertions kept; the
module is the plugin's checks, and the settings come from the plugin's config instead of CFG."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import load_plugin

FOLDER = Path(__file__).resolve().parent.parent


@pytest.fixture
def at():
    load_plugin(FOLDER)
    return sys.modules["nova_plugins.system_check.checks"]


def test_system_check_description_has_updates_example(at):
    desc = at.CHECK_SPEC["description"]
    assert desc.rstrip().endswith("'are there updates waiting'.")


def test_removed_checks_still_answer_with_a_fixed_error(at):
    for name in ("server", "pihole"):
        assert asyncio.run(at.system_check({}, name)) == {"error": "that check is not available"}


def _nova_check(at, monkeypatch, sessions_dir):
    async def no_srctl(*argv, **kw):
        return 1, ""

    monkeypatch.setattr(at, "_run", no_srctl)
    config = {"sessions_dir": sessions_dir, "status_command": ["srctl", "status"]}
    return asyncio.run(at.system_check(config, "nova"))


def test_nova_check_reads_status_from_the_configured_sessions_dir(at, tmp_path, monkeypatch):
    d = tmp_path / "session-1"
    d.mkdir()
    (d / "status.json").write_text(
        json.dumps({"ctx_pct": 41.6, "ctx_tokens": 5, "ctx_limit": 12, "session_s": 120})
    )
    r = _nova_check(at, monkeypatch, str(tmp_path))
    assert r["context_pct"] == 42 and r["context_limit"] == 12 and "sessions_error" not in r


def test_nova_check_without_a_sessions_dir_says_so(at, monkeypatch):
    r = _nova_check(at, monkeypatch, "")
    assert r["sessions_error"] == "no sessions directory set" and "context_pct" not in r

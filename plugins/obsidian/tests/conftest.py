"""Shared by the obsidian tests: the plugin loaded the way core loads it, over a vault made in a
temp folder. Nothing here touches a real vault or a network."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, call_tool, load_plugin

FOLDER = Path(__file__).resolve().parent.parent


@pytest.fixture
def vault(tmp_path):
    """A vault with an allowed folder `Assistant`, a private folder and an outside folder."""
    root = tmp_path / "vault"
    for folder in ("Assistant", "Private", ".obsidian"):
        (root / folder).mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    return root


@pytest.fixture
def notes(vault):
    """make(**config) -> the plugin, its context and `run(tool, **args)`, which runs a tool to its
    result. The vault is the fixture's unless `vault` is given."""

    def make(**config):
        config.setdefault("vault", str(vault))
        # Writing is off by default; the tool tests are about what a write does.
        config.setdefault("write_notes", True)
        plugin = load_plugin(FOLDER, config=config)
        ctx = FakeContext.for_plugin(FOLDER, config=config)

        def run(tool, **args):
            return asyncio.run(call_tool(plugin, tool, ctx, **args))

        return SimpleNamespace(plugin=plugin, ctx=ctx, run=run)

    return make

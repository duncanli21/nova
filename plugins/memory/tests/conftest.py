"""Shared by the memory tests: the plugin loaded the way core loads it, a store in a temp folder,
and a fake helper. Nothing here reaches Hermes or a network."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
NAME = "Juno"  # not the default name: a title that is the default would prove nothing
HANG = object()  # as an answer: the helper never answers


class FakeHelper:
    """The helper slot: `answer` is text, None, an exception to raise, HANG or a function of the
    prompt; every ask is recorded in `calls` as (prompt, limit_s)."""

    HANG = HANG

    def __init__(self, answer=None):
        self.answer, self.calls = answer, []

    async def ask(self, prompt, limit_s):
        self.calls.append((prompt, limit_s))
        if self.answer is HANG:
            await asyncio.sleep(60)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer(prompt) if callable(self.answer) else self.answer


@pytest.fixture
def helper():
    """helper(answer) -> a FakeHelper"""
    return FakeHelper


@pytest.fixture
def memory(tmp_path):
    """make(config=..., **context fields) -> the loaded plugin, a context, its service and modules.
    A second call makes another context of the same load (another session)."""
    data = tmp_path / "data"

    def make(*, config=None, **fields):
        plugin = load_plugin(FOLDER, config=config, data_dir=data)
        module = sys.modules["nova_plugins.memory"]
        fields.setdefault("assistant_name", NAME)
        ctx = FakeContext.for_plugin(FOLDER, config=config, data_dir=data, **fields)
        return SimpleNamespace(
            plugin=plugin,
            plugin_folder=FOLDER,
            config=config,
            ctx=ctx,
            data=data,
            module=module,
            service=module._service(ctx),
            store=module._service(ctx).store,
            store_mod=sys.modules["nova_plugins.memory.store"],
            facts=sys.modules["nova_plugins.memory.facts"],
            digests=sys.modules["nova_plugins.memory.digests"],
            continuity=sys.modules["nova_plugins.memory.continuity"],
        )

    return make


@pytest.fixture
def store(memory):
    """a store in a temp folder, and the plugin's modules: the pieces the old module-level
    functions were"""
    return memory()

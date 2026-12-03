"""Shared by the timer tests: the plugin loaded the way core loads it, the context it keeps from
the server's start, and a fake phone push."""

import asyncio
import functools
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
NAME = "Juno"  # not the default name: a title that is the default would prove nothing


class FakeNotify:
    """The notify slot: records (http, text, title); `answer` is what it returns, or HANG/RAISE."""

    HANG, RAISE = object(), object()

    def __init__(self, answer=True):
        self.answer, self.calls, self.texts = answer, [], []

    async def notify(self, http, text, *, title=""):
        self.calls.append((http, text, title))
        self.texts.append(text)
        if self.answer is self.HANG:
            await asyncio.sleep(60)
        if self.answer is self.RAISE:
            raise RuntimeError("no route")
        return self.answer


@pytest.fixture
def notify():
    """notify(answer=True) -> a FakeNotify"""
    return FakeNotify


@pytest.fixture
def timers(tmp_path):
    """make(**app fields) -> the loaded plugin, its modules, the kept server context `app` (its
    server_start handler has run), and `AT`: the timer functions as the old module had them, bound
    to `app`. Call it inside the test's event loop: a timer is a task on it. The data folder is
    `tmp_path` unless `data_dir` says otherwise."""

    def make(**fields):
        plugin = load_plugin(FOLDER)
        module = sys.modules["nova_plugins.timers"]
        t = sys.modules["nova_plugins.timers.timers"]
        fields.setdefault("assistant_name", NAME)
        fields.setdefault("data_dir", tmp_path)
        app = FakeContext.for_plugin(FOLDER, **fields)
        for handler in plugin.events["server_start"]:
            handler(app)
        at = SimpleNamespace(
            set_timer=functools.partial(t.set_timer, app),
            list_timers=t.list_timers,
            cancel_timer=functools.partial(t.cancel_timer, app),
            _timers=t._timers,
            _expire=functools.partial(t._expire, app),
            _fmt=t._fmt,
        )
        return SimpleNamespace(plugin=plugin, module=module, t=t, app=app, AT=at)

    return make

"""A fake provider of the `helper` slot, loaded the way core loads plugins (a plugin folder in a temp
dir, made the active registry), so a test of core's summarise never runs Hermes and never touches
a network. Not a test file: imported by the tests that need a helper."""
import asyncio
import contextlib
import inspect
import sys

from speakrail import plugins

HANG = object()          # as an answer: the helper never answers
PROVIDER = '''
from speakrail.plugin_api import Plugin

plugin = Plugin()
BEHAVIOUR = [None]


class Helper:
    async def ask(self, prompt, limit_s):
        return await BEHAVIOUR[0](prompt, limit_s)


@plugin.provides("helper")
def helper(ctx):
    return Helper()
'''
MANIFEST = ('name = "fake_helper"\ndescription = "d"\nversion = "1"\ncontacts = []\nhosted_model = false\n'
            'secrets = []\npython_requires = []\n[config]\n')


@contextlib.contextmanager
def provider(tmp_path):
    """the fake helper is the active provider for the block: `answer(x, calls)` sets what it does
    (None, text, an exception to raise, HANG, or a function of the prompt, sync or async) and
    records `(prompt, limit_s)` of each ask in `calls`"""
    folder = tmp_path / "helper_plugins" / "fake_helper"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST, encoding="utf-8")
    (folder / "plugin.py").write_text(PROVIDER, encoding="utf-8")
    registry = plugins.load([tmp_path / "helper_plugins"], {"fake_helper": {"enabled": True}},
                            reserved_tools=set(), context=plugins.app_context)
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)
    module = sys.modules["nova_plugins.fake_helper"]

    def answer(what, calls=None):
        async def behave(prompt, limit_s):
            if calls is not None: calls.append((prompt, limit_s))
            if what is HANG: await asyncio.sleep(60)
            if isinstance(what, BaseException): raise what
            out = what(prompt) if callable(what) else what
            return await out if inspect.isawaitable(out) else out
        module.BEHAVIOUR[0] = behave
    answer(None)
    try: yield answer
    finally: plugins.activate(plugins.Registry())

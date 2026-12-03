"""Shared by the Home Assistant tests: a fake server at the http layer (nothing opens a socket) and
the plugin loaded the way core loads it."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
# ha.invalid is a reserved test domain: nothing may contact it.
URL = "http://ha.invalid:8123"
TOKEN = "tok-invented-value"
SECRETS = {"HA_TOKEN": TOKEN}
NAME = "Juno"  # not the default name: a title that is the default would prove nothing
LISTS = {"todo.to_do": "To-do", "todo.shopping": "Shopping", "todo.reminders": "Reminders"}


class Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeHA:
    """Stands in for aiohttp.ClientSession: answers the Home Assistant calls the plugin makes."""

    def __init__(self, *, down=False, items=None, status=200):
        self.down, self.status, self.calls = down, status, []
        self.items = items if items is not None else ["milk"]

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("json"), kw.get("headers")))
        if self.down:
            raise OSError(f"cannot connect to {url} with {kw.get('headers')}")
        if self.status >= 300:
            return Resp(self.status, "")
        path = url.split(URL, 1)[1]
        if path == "/api/states":
            states = [
                {"entity_id": k, "state": "0", "attributes": {"friendly_name": v}}
                for k, v in LISTS.items()
            ]
            return Resp(200, json.dumps(states))
        if path == "/api/config":
            return Resp(200, json.dumps({"latitude": 47.5, "longitude": -122.25}))
        if path.startswith("/api/services/todo/get_items"):
            entity = kw["json"]["entity_id"]
            body = {"service_response": {entity: {"items": [{"summary": s} for s in self.items]}}}
            return Resp(200, json.dumps(body))
        return Resp(200, "[]")

    def sent(self, fragment):
        """the JSON bodies posted to a path containing `fragment`"""
        return [c[2] for c in self.calls if fragment in c[1]]


@pytest.fixture
def consts():
    return SimpleNamespace(FOLDER=FOLDER, URL=URL, TOKEN=TOKEN, SECRETS=SECRETS, NAME=NAME)


@pytest.fixture
def fake_server():
    """the fake server's class, for a test that needs one that is down or answers an error"""
    return FakeHA


@pytest.fixture
def ha(tmp_path):
    """make(config=..., http=...) -> the plugin, a tool context talking to the fake server, and its
    modules; a second call makes another context of the same plugin (another session)."""

    def make(*, config=None, http=None, secrets=SECRETS, name=NAME):
        cfg = {"url": URL, **(config or {})}
        data = tmp_path / "data"
        plugin = load_plugin(FOLDER, config=cfg, data_dir=data, secrets=secrets)
        module = sys.modules["nova_plugins.home_assistant"]
        ctx = FakeContext.for_plugin(
            FOLDER,
            config=cfg,
            data_dir=data,
            secrets=secrets,
            http=http if http is not None else FakeHA(),
            assistant_name=name,
        )
        return SimpleNamespace(
            plugin=plugin,
            ctx=ctx,
            http=ctx.http,
            data=data,
            module=module,
            home=sys.modules["nova_plugins.home_assistant.home"],
            control=sys.modules["nova_plugins.home_assistant.control"],
            client=sys.modules["nova_plugins.home_assistant.client"],
            reminders=sys.modules["nova_plugins.home_assistant.reminders"],
        )

    return make

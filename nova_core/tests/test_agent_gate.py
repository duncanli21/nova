"""Nova: the coding agent's socket (/agent/ws) is a shell on this machine, so it takes the access
key, this server's own host name and its own origin, and it is not served on a plugin's listener.
Offline: the coding module stays off, so a socket that gets through hears only that it is off."""

import asyncio

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail.harness import server

KEY = "agent-gate-key-5521"


@pytest.fixture
def keyed(cfg, monkeypatch):
    cfg(require_key=True, coding=False, allowed_hosts="")
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)


def connect(query="", headers=None):
    """-> the HTTP status of a refused upgrade, or the first message of an accepted socket"""

    async def go():
        app = web.Application()
        app.router.add_get("/agent/ws", server.agent_ws_handler)
        async with TestClient(TestServer(app)) as c:
            try:
                ws = await c.ws_connect("/agent/ws" + query, headers=headers)
            except aiohttp.WSServerHandshakeError as e:
                return e.status
            msg = await ws.receive_json()
            await ws.close()
            return msg

    return asyncio.run(go())


def paths(app):
    return {r.resource.canonical for r in app.router.routes()}


def test_no_key_or_a_wrong_key_is_refused(keyed):
    assert connect() == 401
    assert connect("?ck=wrong") == 401


def test_the_right_key_reaches_the_agent(keyed):
    # through the gate: told the coding module is off
    assert connect(f"?ck={KEY}")["type"] == "error"


def test_another_origin_or_host_name_is_refused_even_with_the_key(keyed):
    assert connect(f"?ck={KEY}", {"Origin": "http://evil.example"}) == 403
    assert connect(f"?ck={KEY}", {"Host": "evil.example", "Origin": "http://evil.example"}) == 403


def test_a_plugin_listener_does_not_serve_the_agent(keyed):
    direct, plugin = web.Application(), web.Application()
    server.add_routes(direct)
    server.add_plugin_routes(plugin)
    assert "/agent/ws" in paths(direct) and "/live/agent/ws" in paths(direct)
    assert not {p for p in paths(plugin) if "/agent" in p}

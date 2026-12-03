"""The voice sockets answer only to this server's own host names.

A page on another site can make its name resolve to 127.0.0.1 (DNS rebinding); the browser then
sends `Host: that.name` and an `Origin` that matches it, so the Origin check alone passes. The
sockets and the live API therefore also check the Host.
"""

import asyncio
import dataclasses

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from speakrail import config
from speakrail.gateway import control
from speakrail.gateway.live import TAG_LISTENER, TAG_ORIGINS
from speakrail.harness import server


def request(host, listener=""):
    req = make_mocked_request("GET", "/ws", headers={"Host": host, "Origin": f"http://{host}"})
    if listener:
        req[TAG_LISTENER] = listener
        req[TAG_ORIGINS] = (host,)
    return req


@pytest.fixture
def cfg(monkeypatch):
    def put(**values):
        monkeypatch.setattr(control, "CFG", dataclasses.replace(control.CFG, **values))

    put()
    return put


OWN = ["127.0.0.1:8180", "localhost:8180", "LOCALHOST:8180", "[::1]:8180", "127.0.0.1", "[::1]"]
OTHER = ["evil.example:8080", "evil.example", "mini.example:8080", "localhost.evil.example:8080"]


@pytest.mark.parametrize("host", OWN)
def test_this_machines_names_pass(cfg, host):
    assert control.host_allowed(request(host))


@pytest.mark.parametrize("host", OTHER)
def test_another_name_is_refused(cfg, host):
    assert not control.host_allowed(request(host))


def test_ui_host_and_allowed_hosts_pass(cfg):
    cfg(ui_host="nova.tail1234.ts.net", allowed_hosts="nas.lan , mini.lan")
    for host in ("nova.tail1234.ts.net:8080", "nas.lan:8080", "NAS.lan", "mini.lan:8080"):
        assert control.host_allowed(request(host)), host
    assert not control.host_allowed(request("evil.example:8080"))


def test_a_plugin_listener_is_its_own_check(cfg):
    assert control.host_allowed(request("nova.tail1234.ts.net", listener="tailscale"))


def test_rebound_requests_get_403_on_every_socket(cfg):
    async def go():
        app = web.Application()
        server.add_routes(app)
        rebound = {"Host": "evil.example:8080", "Origin": "http://evil.example:8080"}
        codes = {}
        upgrade = {
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        async with TestClient(TestServer(app)) as client:
            for path in ("/ws", "/live/ws", "/debug/ws", "/v1/live/sessions"):
                reply = await client.get(path, headers={**rebound, **upgrade})
                codes[path] = reply.status
        return codes

    codes = asyncio.run(go())
    assert codes == {"/ws": 403, "/live/ws": 403, "/debug/ws": 403, "/v1/live/sessions": 403}


def test_allowed_hosts_setting_loads(tmp_path):
    (tmp_path / "nova.toml").write_text('[access]\nallowed_hosts = "nas.lan"\n')
    assert config.load(env={"NOVA_HOME": str(tmp_path)}).allowed_hosts == "nas.lan"
    env = {"NOVA_HOME": str(tmp_path), "NOVA_ALLOWED_HOSTS": "b.lan"}
    assert config.load(env=env).allowed_hosts == "b.lan"
    assert config.load(env={"NOVA_HOME": str(tmp_path / "none")}).allowed_hosts == ""

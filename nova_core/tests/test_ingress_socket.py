"""The socket core opens for a local proxy: what a plugin may declare, and what a request on it
carries.

A web page in a browser can reach a loopback port and forge any header; it cannot open a Unix
socket. So the socket is where a proxy's identity headers may be believed, and only there.
"""

import asyncio
import os
import socket
import stat
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import plugins
from speakrail.harness import ingress
from speakrail.plugin_api import Listener
from speakrail.plugin_api.testing import FakeContext

MANIFEST = """name = "{name}"
description = "a listener"
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
"""

LISTENER = """
from speakrail.plugin_api import Listener, Plugin

plugin = Plugin()


@plugin.listener("probe")
def probe(ctx):
    return Listener(unix_path=ctx.data_dir / "probe.sock")


@plugin.trust("probe")
def trust(req, config):
    return False
"""


def add_plugin(root: Path, name: str, body: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST.format(name=name), encoding="utf-8")
    (folder / "plugin.py").write_text(body, encoding="utf-8")
    return folder


def load(root: Path, data_dir: Path, *names: str) -> plugins.Registry:
    """load the plugin folders under `root` as the server's loader does, each enabled"""
    names = names or tuple(folder.name for folder in sorted(root.iterdir()))
    tables = {name: {"enabled": True} for name in names}
    return plugins.load(
        [root],
        tables,
        overrides={},
        reserved_tools=(),
        context=lambda loaded: FakeContext.for_plugin(
            loaded.manifest.folder, data_dir=data_dir, config=loaded.config
        ),
    )


def status_of(registry: plugins.Registry, name: str) -> plugins.Status:
    return next(s for s in registry.statuses if s.name == name)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "plugins"


def test_a_listener_is_built_at_load_and_registered_under_its_name(root, tmp_path):
    add_plugin(root, "probe", LISTENER)
    registry = load(root, tmp_path)
    assert status_of(registry, "probe").state == "on"
    assert registry.ingress_listeners() == [("probe", Listener(unix_path=tmp_path / "probe.sock"))]


def test_a_listener_without_a_trust_provider_is_a_load_problem(root, tmp_path):
    body = LISTENER.split("@plugin.trust")[0]
    add_plugin(root, "probe", body)
    registry = load(root, tmp_path)
    assert status_of(registry, "probe").state == "skipped"
    assert "has no trust provider" in status_of(registry, "probe").reason


def test_the_socket_must_live_in_the_plugins_own_data_folder(root, tmp_path):
    body = LISTENER.replace(
        'Listener(unix_path=ctx.data_dir / "probe.sock")',
        'Listener(unix_path=ctx.data_dir.parent / "elsewhere.sock")',
    )
    add_plugin(root, "probe", body)
    registry = load(root, tmp_path)
    assert status_of(registry, "probe").state == "skipped"
    assert "must be in the plugin's data folder" in status_of(registry, "probe").reason


def test_origins_must_be_bare_host_names(root, tmp_path):
    body = LISTENER.replace(
        'Listener(unix_path=ctx.data_dir / "probe.sock")',
        'Listener(unix_path=ctx.data_dir / "probe.sock", origins=("https://x.example/",))',
    )
    add_plugin(root, "probe", body)
    registry = load(root, tmp_path)
    assert status_of(registry, "probe").state == "skipped"
    assert "bare host names" in status_of(registry, "probe").reason


def test_a_second_plugin_may_not_claim_the_same_listener_name(tmp_path):
    root = tmp_path / "plugins"
    add_plugin(root, "first", LISTENER)
    add_plugin(root, "second", LISTENER)
    registry = plugins.load(
        [root],
        {"first": {"enabled": True}, "second": {"enabled": True}},
        overrides={},
        reserved_tools=(),
        context=lambda loaded: FakeContext.for_plugin(
            loaded.manifest.folder, data_dir=tmp_path / loaded.manifest.name, config=loaded.config
        ),
    )
    assert status_of(registry, "first").state == "on"
    assert status_of(registry, "second").state == "skipped"
    assert "already provided by plugin 'first'" in status_of(registry, "second").reason


async def request_over(path: Path, host: str = "nova.example") -> dict:
    """one GET / over the socket, as a proxy would carry it, answered by the routes' own dict"""
    connector = aiohttp.UnixConnector(path=str(path))
    async with aiohttp.ClientSession(connector=connector) as client:
        reply = await client.get(f"http://{host}/", headers={"Tailscale-User-Login": "a@b"})
        return await reply.json()


def test_the_socket_serves_the_ui_and_tags_its_requests(tmp_path):
    path = tmp_path / "probe.sock"
    seen = {}

    def routes(app):
        async def page(request):
            seen.update(
                listener=request.get(ingress.TAG_LISTENER),
                origins=tuple(request.get(ingress.TAG_ORIGINS) or ()),
                host=request.host,
            )
            return web.json_response(seen)

        app.router.add_get("/", page)

    async def go():
        listeners = [("probe", Listener(unix_path=path, origins=("nova.example",)))]
        runners = await ingress.start(listeners, routes)
        try:
            return await request_over(path), runners
        finally:
            await ingress.stop(runners)

    seen_at, runners = asyncio.run(go())
    assert seen_at == {"listener": "probe", "origins": ["nova.example"], "host": "nova.example"}
    assert len(runners) == 1
    assert not path.exists()


def test_a_request_on_the_main_listener_carries_no_tag():
    async def go():
        app = web.Application()

        async def page(request):
            return web.json_response({"listener": request.get(ingress.TAG_LISTENER)})

        app.router.add_get("/", page)
        async with TestClient(TestServer(app)) as client:
            return await (await client.get("/")).json()

    assert asyncio.run(go()) == {"listener": None}


def test_the_socket_is_private_to_this_account(tmp_path):
    path = tmp_path / "probe.sock"

    async def go():
        runners = await ingress.start([("probe", Listener(unix_path=path))], lambda app: None)
        try:
            return stat.S_IMODE(path.stat().st_mode)
        finally:
            await ingress.stop(runners)

    assert asyncio.run(go()) == ingress.SOCKET_MODE == 0o600


async def ok(request):
    return web.json_response({"ok": True})


def test_a_stale_socket_file_is_replaced(tmp_path):
    path = tmp_path / "probe.sock"
    old = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old.bind(str(path))
    old.close()  # a socket file nobody listens on any more, as a crash leaves it
    assert path.exists()

    def routes(app):
        app.router.add_get("/", ok)

    async def go():
        runners = await ingress.start([("probe", Listener(unix_path=path))], routes)
        try:
            return await request_over(path)
        finally:
            await ingress.stop(runners)

    assert asyncio.run(go()) == {"ok": True}


def test_a_live_socket_is_not_stolen(tmp_path):
    path = tmp_path / "probe.sock"

    def routes(app):
        app.router.add_get("/", ok)

    async def go():
        first = await ingress.start([("probe", Listener(unix_path=path))], routes)
        second = await ingress.start([("probe", Listener(unix_path=path))], routes)
        try:
            return second, await request_over(path)
        finally:
            await ingress.stop(first)

    second, answer = asyncio.run(go())
    assert second == []
    assert answer == {"ok": True}


def test_a_file_that_is_not_a_socket_is_left_alone(tmp_path):
    path = tmp_path / "probe.sock"
    path.write_text("not a socket", encoding="utf-8")

    runners = asyncio.run(ingress.start([("probe", Listener(unix_path=path))], lambda app: None))
    assert runners == []
    assert path.read_text(encoding="utf-8") == "not a socket"


def test_the_socket_is_0600_from_the_first_moment_even_under_a_permissive_umask(tmp_path):
    """The mode a connect is checked against; a world-writable umask must not leave a window."""
    path = tmp_path / "i" / "s.sock"
    old = os.umask(0)
    try:
        runners = asyncio.run(
            ingress.start([("probe", Listener(unix_path=path))], lambda app: None)
        )
    finally:
        os.umask(old)
    try:
        assert stat.S_IMODE(path.stat().st_mode) == ingress.SOCKET_MODE == 0o600
    finally:
        asyncio.run(ingress.stop(runners))


def test_the_folder_that_holds_the_socket_is_this_accounts_alone(tmp_path):
    path = tmp_path / "i" / "s.sock"

    async def go():
        runners = await ingress.start([("probe", Listener(unix_path=path))], lambda app: None)
        try:
            return stat.S_IMODE(path.parent.stat().st_mode)
        finally:
            await ingress.stop(runners)

    assert asyncio.run(go()) == 0o700


def test_a_socket_folder_other_accounts_can_reach_is_refused(tmp_path):
    path = tmp_path / "i" / "s.sock"
    path.parent.mkdir(parents=True)
    os.chmod(path.parent, 0o755)

    runners = asyncio.run(ingress.start([("probe", Listener(unix_path=path))], lambda app: None))
    assert runners == []
    assert not path.exists()


def test_a_symlinked_socket_folder_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    path = tmp_path / "i" / "s.sock"
    path.parent.symlink_to(real)

    runners = asyncio.run(ingress.start([("probe", Listener(unix_path=path))], lambda app: None))
    assert runners == []
    assert list(real.iterdir()) == []


def test_a_data_folder_other_accounts_can_write_is_refused(tmp_path):
    """Another account could rename the socket's folder and put a socket of its own there."""
    path = tmp_path / "d" / "i" / "s.sock"
    path.parent.parent.mkdir()
    os.chmod(path.parent.parent, 0o777)

    runners = asyncio.run(ingress.start([("probe", Listener(unix_path=path))], lambda app: None))
    assert runners == []
    assert not path.exists()


def test_a_stale_socket_of_another_account_is_not_removed(tmp_path, monkeypatch):
    path = tmp_path / "probe.sock"
    old = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old.bind(str(path))
    old.close()
    monkeypatch.setattr(ingress, "own_uid", lambda: os.geteuid() + 1)

    with pytest.raises(OSError):
        ingress._clear(path)
    assert path.exists()


def test_a_plugin_listener_serves_no_debug_ui_and_no_control_routes(tmp_path):
    """The socket faces the whole tailnet: the measurement UI and the engine controls are the
    machine owner's, and are not served there at all."""
    from speakrail.harness import server

    path = tmp_path / "i" / "s.sock"

    async def go():
        runners = await ingress.start(
            [("probe", Listener(unix_path=path))], server.add_plugin_routes
        )
        try:
            connector = aiohttp.UnixConnector(path=str(path))
            async with aiohttp.ClientSession(connector=connector) as client:
                seen = {}
                for method, where in (
                    ("get", "/debug/"),
                    ("get", "/debug/static/live.js"),
                    ("post", "/v1/control/offload"),
                    ("get", "/v1/control/status"),
                ):
                    reply = await getattr(client, method)(f"http://nova.example{where}")
                    seen[where] = reply.status
                return seen
        finally:
            await ingress.stop(runners)

    assert asyncio.run(go()) == {
        "/debug/": 404,
        "/debug/static/live.js": 404,
        "/v1/control/offload": 404,
        "/v1/control/status": 404,
    }


def test_a_plugin_listener_still_serves_the_page_and_its_api(tmp_path):
    from speakrail.harness import server

    path = tmp_path / "i" / "s.sock"

    async def go():
        runners = await ingress.start(
            [("probe", Listener(unix_path=path))], server.add_plugin_routes
        )
        try:
            connector = aiohttp.UnixConnector(path=str(path))
            async with aiohttp.ClientSession(connector=connector) as client:
                page = await client.get("http://nova.example/")
                api = await client.get("http://nova.example/api/state")
                return page.status, api.status
        finally:
            await ingress.stop(runners)

    page, api = asyncio.run(go())
    assert page == 200
    assert api == 401  # the key is required, and a guest has none


def test_a_request_that_came_through_funnel_is_refused_on_the_socket(tmp_path):
    """The one thing this plugin must never be behind; refused whatever the routes say."""
    path = tmp_path / "i" / "s.sock"

    def routes(app):
        app.router.add_get("/", ok)

    async def go():
        runners = await ingress.start([("probe", Listener(unix_path=path))], routes)
        try:
            connector = aiohttp.UnixConnector(path=str(path))
            async with aiohttp.ClientSession(connector=connector) as client:
                reply = await client.get(
                    "http://nova.example/", headers={"Tailscale-Funnel-Request": "true"}
                )
                plain = await client.get("http://nova.example/")  # a plain one still works
                return reply.status, plain
        finally:
            await ingress.stop(runners)

    status, plain = asyncio.run(go())
    assert status == 403
    assert plain.status == 200

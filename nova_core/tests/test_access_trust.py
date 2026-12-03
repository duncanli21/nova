"""Trust a plugin can add to a request, and the origin a proxy's page may come from.

The access key is checked first and stays the fallback on every listener. A plugin's provider is
asked only for a request that arrived on the socket its listener owns, and it can only answer
True: a forged identity header on the loopback port, where any browser page can send one, gets
nothing.
"""

import asyncio
from pathlib import Path
from types import MappingProxyType

import aiohttp
import pytest
from aiohttp import web
from speakrail import plugins
from speakrail.gateway.live import origin_allowed
from speakrail.harness import ingress
from speakrail.harness.access import check_key, provider_gave, provider_trust
from speakrail.plugin_api import Listener, Plugin

KEY = "right-key-4471"
OWNER = "owner@example.com"
GUEST = "guest@example.com"


class Request:
    """what the checks read of a request: the headers, host, peer and what it arrived on"""

    def __init__(
        self,
        *,
        host="127.0.0.1:8180",
        origin=None,
        login=None,
        remote="127.0.0.1",
        method="GET",
        site=None,
        upgrade=None,
    ):
        self.headers = {
            key: value
            for key, value in {
                "Origin": origin,
                "Tailscale-User-Login": login,
                "Sec-Fetch-Site": site,
                "Upgrade": upgrade,
            }.items()
            if value
        }
        self.host = host
        self.remote = remote
        self.method = method
        self.tags = {}

    def get(self, key, default=None):
        return self.tags.get(key, default)


def listener_request(**fields):
    """a request as a proxy carries it: on the plugin's listener, with the proxy's host"""
    request = Request(host="nova.example.ts.net", remote="", **fields)
    request.tags[ingress.TAG_LISTENER] = "proxy"
    request.tags[ingress.TAG_ORIGINS] = ("nova.example.ts.net",)
    return request


def trust_plugin(*, answer=None):
    plugin = Plugin()

    @plugin.listener("proxy")
    def where(ctx):
        return Listener(unix_path=Path("/example/proxy.sock"))

    @plugin.trust("proxy")
    def who(req, config):
        if answer is not None:
            return answer(req, config)
        return req.headers.get("tailscale-user-login") in config["trusted_logins"]

    return plugin


@pytest.fixture
def proxied(monkeypatch):
    """the plugin above as the active registry, its provider asked for the listener 'proxy'"""
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)

    def make(*, answer=None):
        manifest = plugins.Manifest(
            name="proxy_plugin",
            description="d",
            version="1",
            contacts=(),
            hosted_model=False,
            secrets=(),
            python_requires=(),
            defaults={},
            folder=Path("proxy_plugin"),
        )
        loaded = plugins.Loaded(
            manifest,
            trust_plugin(answer=answer),
            MappingProxyType({"trusted_logins": (OWNER,)}),
        )
        registry = plugins.Registry()
        registry.add(loaded, ingress={"proxy": Listener(unix_path=Path("/example/proxy.sock"))})
        plugins.activate(registry)

    return make


def test_a_forged_identity_header_on_the_loopback_port_is_not_trusted(proxied):
    proxied()
    request = Request(login=OWNER)
    assert check_key(None, request) is False
    assert check_key(KEY, request) is True


def test_a_listed_login_on_the_plugins_listener_is_trusted_without_the_key(proxied):
    proxied()
    assert check_key(None, listener_request(login=OWNER)) is True


def test_a_login_not_listed_is_not_trusted_on_the_listener(proxied):
    proxied()
    assert check_key(None, listener_request(login=GUEST)) is False


def test_the_key_still_opens_the_plugins_listener(proxied):
    proxied()
    assert check_key(KEY, listener_request(login=GUEST)) is True


def test_a_provider_that_raises_adds_no_trust(proxied):
    def boom(req, config):
        raise RuntimeError("not today")

    proxied(answer=boom)
    assert check_key(None, listener_request(login=OWNER)) is False


def test_a_truthy_answer_that_is_not_true_adds_no_trust(proxied):
    proxied(answer=lambda req, config: "yes")
    assert check_key(None, listener_request(login=OWNER)) is False


def test_a_provider_is_asked_only_for_its_own_listener(proxied):
    asked = []

    def watch(req, config):
        asked.append(req.listener)
        return True

    proxied(answer=watch)
    request = Request(login=OWNER)
    request.tags[ingress.TAG_LISTENER] = "another"
    assert check_key(None, request) is False
    assert asked == []
    assert check_key(None, listener_request(login=OWNER)) is True
    assert asked == ["proxy"]


def test_the_plugins_own_config_is_given_to_its_provider(proxied):
    seen = {}
    proxied(answer=lambda req, config: seen.update(config) or False)
    check_key(None, listener_request(login=OWNER))
    assert seen == {"trusted_logins": (OWNER,)}


def test_the_configured_origin_is_accepted_on_the_plugins_listener(proxied):
    proxied()
    request = listener_request(origin="https://nova.example.ts.net")
    request.host = "127.0.0.1:8180"  # a proxy that rewrites Host to its target
    assert origin_allowed(request) is True


def test_the_configured_origin_is_refused_on_the_main_listener(proxied):
    proxied()
    request = Request(host="127.0.0.1:8180", origin="https://nova.example.ts.net")
    assert origin_allowed(request) is False


def test_another_origin_is_refused_on_the_plugins_listener(proxied):
    proxied()
    request = listener_request(origin="https://elsewhere.example")
    request.host = "127.0.0.1:8180"
    assert origin_allowed(request) is False


def test_the_servers_own_origin_still_passes(proxied):
    proxied()
    request = Request(host="127.0.0.1:8180", origin="http://127.0.0.1:8180")
    assert origin_allowed(request) is True
    assert origin_allowed(Request(host="127.0.0.1:8180")) is True


def test_a_login_through_the_real_socket_is_trusted_and_a_guest_is_not(proxied, tmp_path):
    """the whole path: a request over the Unix socket, tagged by core, through check_key"""
    proxied()
    path = tmp_path / "proxy.sock"
    answers = {}

    def routes(app):
        async def page(request):
            answers[request.headers["Tailscale-User-Login"]] = check_key(None, request)
            return web.json_response({"ok": True})

        app.router.add_get("/", page)

    async def go():
        runners = await ingress.start([("proxy", Listener(unix_path=path))], routes)
        try:
            connector = aiohttp.UnixConnector(path=str(path))
            async with aiohttp.ClientSession(connector=connector) as client:
                for login in (OWNER, GUEST):
                    await client.get(
                        "http://nova.example.ts.net/", headers={"Tailscale-User-Login": login}
                    )
        finally:
            await ingress.stop(runners)

    asyncio.run(go())
    assert answers == {OWNER: True, GUEST: False}


def test_a_trusted_login_may_not_change_anything_without_the_page_itself(proxied):
    """A device's login is ambient: a script or another local user's program on it, or a curl,
    would otherwise act as the owner without ever holding the key."""
    proxied()
    post = listener_request(login=OWNER, method="POST")
    assert check_key(None, post) is False
    assert check_key(KEY, post) is True


def test_a_trusted_login_may_not_open_a_websocket_without_the_page_itself(proxied):
    proxied()
    assert check_key(None, listener_request(login=OWNER, upgrade="websocket")) is False


def test_a_trusted_post_from_the_page_itself_is_trusted(proxied):
    proxied()
    post = listener_request(login=OWNER, method="POST", origin="https://nova.example.ts.net")
    assert check_key(None, post) is True


def test_a_trusted_post_from_another_origin_is_not_trusted(proxied):
    proxied()
    post = listener_request(login=OWNER, method="POST", origin="https://elsewhere.example")
    assert check_key(None, post) is False


def test_a_trusted_websocket_from_the_page_itself_is_trusted(proxied):
    proxied()
    upgrade = listener_request(
        login=OWNER, upgrade="websocket", site="same-origin", origin="https://nova.example.ts.net"
    )
    assert check_key(None, upgrade) is True


def test_a_cross_site_signal_beats_a_matching_origin(proxied):
    proxied()
    post = listener_request(
        login=OWNER, method="POST", origin="https://nova.example.ts.net", site="cross-site"
    )
    assert check_key(None, post) is False


def test_a_trusted_read_stays_trusted_without_an_origin(proxied):
    """The drawer polls with GETs a browser sends no Origin on; they change nothing."""
    proxied()
    assert check_key(None, listener_request(login=OWNER)) is True


def test_the_api_is_never_open_without_an_api_token(proxied, monkeypatch):
    """With no token set there is nothing to check, so the token check fails closed on the loopback
    port too (a server started by hand, as `--stub` is, has no token) and on a plugin's listener,
    which every tailnet member can reach."""
    from speakrail.gateway.live import token_ok

    monkeypatch.delenv("SPEAKRAIL_API_TOKEN", raising=False)
    assert token_ok(listener_request()) is False
    assert token_ok(Request()) is False
    monkeypatch.setenv("SPEAKRAIL_API_TOKEN", "a-token-for-this-test")
    assert token_ok(Request()) is False, "no Authorization header"
    request = Request()
    request.headers["Authorization"] = "Bearer a-token-for-this-test"
    assert token_ok(request) is True


def test_a_request_through_a_listener_is_never_local(proxied):
    """`local_host` lets a local page in without the key; a proxy's request is not that page,
    whatever name it carries (an owner's ui_host may even be the tailnet name)."""
    from speakrail.gateway.control import local_host

    proxied()
    assert local_host(Request()) is True
    local_but_proxied = Request(host="127.0.0.1:8180")
    local_but_proxied.tags[ingress.TAG_LISTENER] = "proxy"
    assert local_host(local_but_proxied) is False


def test_a_provider_is_asked_again_while_a_session_runs(proxied):
    """A trusted session is not trusted once: core re-asks the provider, so a listener that is
    gone or a provider that changed its mind ends it at the next control message."""
    answers = [True, False]
    proxied(answer=lambda req, config: answers.pop(0))
    request = listener_request(login=OWNER)
    assert provider_trust(request) is True
    assert provider_trust(request) is False
    assert provider_trust(Request(login=OWNER)) is False  # the port never asks a provider


def test_a_session_a_login_trusted_is_revoked_when_the_provider_says_no(proxied):
    from speakrail.harness.server import trust_gone

    answers = [True, False]  # what the provider says at connect, then at a control message
    proxied(answer=lambda req, config: answers.pop(0))
    request = listener_request(login=OWNER)
    guarded = provider_gave(None, request)
    assert guarded is True
    assert trust_gone(request, guarded) is True


def test_a_session_opened_with_the_key_is_never_revoked_by_the_provider(proxied):
    """A tailnet visitor who is not in trusted_logins but types the key keeps the session the
    key gave: the provider is not what let them in, so its answers cannot end them."""
    from speakrail.harness.server import trust_gone

    proxied(answer=lambda req, config: False)  # a guest login
    request = listener_request(login=GUEST)
    assert check_key(KEY, request) is True
    guarded = provider_gave(KEY, request)
    assert guarded is False
    for _ in range(3):  # play_start, unmute, interrupt: a control message each turn
        assert check_key(KEY, request) is True
        assert trust_gone(request, guarded) is False


def test_a_request_on_the_port_is_never_a_provider_session(proxied):
    from speakrail.harness.server import trust_gone

    proxied(answer=lambda req, config: True)
    assert provider_gave(None, Request(login=OWNER)) is False
    assert trust_gone(Request(login=OWNER), False) is False

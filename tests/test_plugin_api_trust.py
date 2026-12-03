"""A plugin's listener and its trust provider: what it may register, and what it is given.

The listener is a Unix socket core opens for a local proxy; the trust provider is the one test
that decides which identity headers on that socket are believed. Core adds trust, never removes
the access key, so the provider answers a plain True or False about one request.
"""

import dataclasses
from pathlib import Path

import pytest
from speakrail.plugin_api import Listener, Plugin, PluginError, TrustRequest


def test_a_listener_registers_a_sync_factory_under_its_name():
    plugin = Plugin()

    @plugin.listener("proxy")
    def proxy(ctx):
        return Listener(unix_path=Path("/example/proxy.sock"))

    assert plugin.listeners == {"proxy": proxy}


def test_a_trust_provider_registers_for_a_listener_of_the_same_plugin():
    plugin = Plugin()

    @plugin.listener("proxy")
    def proxy(ctx):
        return Listener(unix_path=Path("/example/proxy.sock"))

    @plugin.trust("proxy")
    def trust(req, config):
        return False

    assert plugin.trusts == {"proxy": trust}


@pytest.mark.parametrize("name", ["Proxy", "pro-xy", "1proxy", "", "proxy.sock", "pro xy", 3])
def test_a_listener_name_must_be_lower_case_letters_digits_and_underscores(name):
    with pytest.raises(PluginError, match="listener"):
        Plugin().listener(name)


def test_a_listener_name_is_registered_once():
    plugin = Plugin()

    @plugin.listener("proxy")
    def first(ctx): ...

    with pytest.raises(PluginError, match="already registered"):

        @plugin.listener("proxy")
        def second(ctx): ...


def test_a_trust_provider_needs_the_listener_registered_before_it():
    plugin = Plugin()
    with pytest.raises(PluginError, match="needs listener"):

        @plugin.trust("proxy")
        def trust(req, config):
            return False


def test_a_trust_provider_name_is_registered_once():
    plugin = Plugin()

    @plugin.listener("proxy")
    def proxy(ctx): ...

    @plugin.trust("proxy")
    def trust(req, config):
        return False

    with pytest.raises(PluginError, match="already registered"):

        @plugin.trust("proxy")
        def again(req, config):
            return False


def test_an_async_trust_provider_is_refused():
    plugin = Plugin()

    @plugin.listener("proxy")
    def proxy(ctx): ...

    with pytest.raises(PluginError, match="sync function"):

        @plugin.trust("proxy")
        async def trust(req, config):
            return False


def test_a_trust_provider_takes_the_request_and_the_plugins_config():
    plugin = Plugin()

    @plugin.listener("proxy")
    def proxy(ctx): ...

    with pytest.raises(PluginError, match="2 positional"):

        @plugin.trust("proxy")
        def trust(req):
            return False


def test_the_facts_a_trust_provider_is_given_cannot_be_changed():
    request = TrustRequest(listener="proxy", peer=None, host="example", headers={})
    with pytest.raises(dataclasses.FrozenInstanceError):
        request.host = "other"


def test_a_listener_has_no_origins_unless_it_names_them():
    assert Listener(unix_path=Path("/example/proxy.sock")).origins == ()
    named = Listener(unix_path=Path("/example/proxy.sock"), origins=("nova.example",))
    assert named.origins == ("nova.example",)

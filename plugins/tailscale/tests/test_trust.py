"""Trust by tailnet login: who on the tailnet opens the page as the owner, and on what proof.

The proof is the socket, not the header: core asks this plugin only about requests on its own
Unix socket, which a browser cannot open, and never about the loopback port, where any page can
send the same header.
"""

import pytest
from speakrail.plugin_api import Listener, PluginError, TrustRequest
from speakrail.plugin_api.testing import FakeContext, load_plugin

from .conftest import FOLDER, HOST, OWNER, socket_of


def request_for(login=None, funnel=False):
    headers = {}
    if login is not None:
        headers["tailscale-user-login"] = login
    if funnel:
        headers["tailscale-funnel-request"] = "true"
    return TrustRequest(listener="tailscale", peer=None, host=HOST, headers=headers)


def trust_of(plugin, config):
    return plugin.trusts["tailscale"]


@pytest.fixture
def plugin(tmp_path, fake_binary):
    return load_plugin(
        FOLDER,
        config={"binary": fake_binary, "trusted_logins": [OWNER]},
        data_dir=tmp_path / "data",
    )


def test_a_listed_login_is_trusted(plugin):
    listed = {"trusted_logins": [OWNER]}
    assert trust_of(plugin, listed)(request_for(OWNER), listed) is True


def test_a_login_not_listed_is_not_trusted(plugin):
    listed = {"trusted_logins": [OWNER, "second@example.com"]}
    assert trust_of(plugin, listed)(request_for("guest@example.com"), listed) is False


def test_a_missing_login_is_not_trusted(plugin):
    listed = {"trusted_logins": [OWNER]}
    assert trust_of(plugin, listed)(request_for(), listed) is False
    assert trust_of(plugin, listed)(request_for("   "), listed) is False


def test_the_login_is_compared_ignoring_case_and_spaces(plugin):
    listed = {"trusted_logins": [OWNER]}
    assert trust_of(plugin, listed)(request_for(f"  {OWNER.upper()} "), listed) is True


def test_no_login_is_trusted_while_the_list_is_empty(plugin):
    empty = {"trusted_logins": []}
    assert trust_of(plugin, empty)(request_for(OWNER), empty) is False


def test_a_funnel_request_is_never_trusted(plugin):
    listed = {"trusted_logins": [OWNER]}
    assert trust_of(plugin, listed)(request_for(OWNER, funnel=True), listed) is False


def test_the_listener_is_the_plugins_own_socket_and_names_the_configured_origin(plugin, tmp_path):
    ctx = FakeContext.for_plugin(FOLDER, config={"hostname": HOST}, data_dir=tmp_path / "data")
    listener = plugin.listeners["tailscale"](ctx)
    assert listener == Listener(unix_path=socket_of(ctx), origins=(HOST,))


def test_the_listener_has_no_origin_until_one_is_configured(plugin, tmp_path):
    ctx = FakeContext.for_plugin(FOLDER, config={"hostname": ""}, data_dir=tmp_path / "data")
    assert plugin.listeners["tailscale"](ctx).origins == ()


def test_a_trusted_login_must_be_text_without_spaces(tmp_path, fake_binary):
    with pytest.raises(PluginError) as raised:
        load_plugin(FOLDER, config={"binary": fake_binary, "trusted_logins": ["two words"]})
    assert "without spaces" in str(raised.value)


def test_the_panel_counts_trusted_logins_without_naming_them(plugin, tmp_path):
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"trusted_logins": ["a@example.com", "b@example.com"]},
        data_dir=tmp_path / "data",
    )
    rows = plugin.panels["Tailscale"](ctx)
    assert [row["id"] for row in rows] == ["serve", "trust"]
    assert rows[1]["text"] == "Trusted logins: 2"
    assert all("example.com" not in row["text"] + row.get("detail", "") for row in rows)


def test_the_panel_says_when_nobody_is_trusted(plugin, tmp_path):
    ctx = FakeContext.for_plugin(FOLDER, config={}, data_dir=tmp_path / "data")
    assert plugin.panels["Tailscale"](ctx)[1]["text"] == "Trusted logins: none"


def test_the_plugin_registers_one_listener_with_one_trust_provider(plugin):
    assert list(plugin.listeners) == ["tailscale"]
    assert list(plugin.trusts) == ["tailscale"]


def test_a_unicode_lookalike_login_does_not_match_an_ascii_one(plugin):
    """Case folding is ASCII here, as Tailscale's is: the Kelvin sign is not a k."""
    listed = {"trusted_logins": ["kelvin@example.com"]}
    assert trust_of(plugin, listed)(request_for("\u212a" + "elvin@example.com"), listed) is False

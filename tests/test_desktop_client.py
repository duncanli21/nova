"""Who may act on this computer's desktop (harness/access.py: desktop_client, peer_is_loopback),
and that the session's settings carry the answer (server.micro_cfg -> MicroCfg.desktop).

The rule: trusted, from a loopback socket, on the main listener, naming this machine, through no
proxy. A client on the tailnet or the LAN is never let in, whatever headers it sends.
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import make_mocked_request
from speakrail.gateway.live import TAG_LISTENER
from speakrail.harness import access, server

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import server_args  # noqa: E402

KEY = "a-long-enough-test-key-0123456789"


def request(peer="127.0.0.1", host="localhost:8180", headers=None, listener="", transport=True):
    tr = None
    if transport:
        tr = Mock()
        tr.get_extra_info.return_value = (peer, 50000) if isinstance(peer, str) and peer else peer
    req = make_mocked_request("GET", "/ws", headers={"Host": host, **(headers or {})}, transport=tr)
    if listener:
        req[TAG_LISTENER] = listener
    return req


def test_a_trusted_local_page_may():
    assert access.desktop_client(request(), True)


@pytest.mark.parametrize("peer", ["127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1"])
def test_every_loopback_spelling_counts(peer):
    assert access.desktop_client(request(peer=peer), True)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1:8180", "[::1]:8180"])
def test_this_machines_own_names_count(host):
    assert access.desktop_client(request(host=host), True)


def test_an_untrusted_client_may_not_even_from_this_computer():
    assert not access.desktop_client(request(), False)


@pytest.mark.parametrize(
    "peer", ["198.51.100.20", "203.0.113.30", "198.51.100.7", "::ffff:203.0.113.5"]
)
def test_a_lan_or_tailnet_peer_may_not_even_naming_localhost_with_the_key(peer):
    assert not access.desktop_client(request(peer=peer, host="localhost:8180"), True)


def test_a_loopback_peer_under_another_name_may_not():
    """DNS rebinding, or a proxy on this computer carrying the tailnet name."""
    assert not access.desktop_client(request(host="nova.tail1234.ts.net"), True)
    assert not access.desktop_client(request(host="evil.example:8180"), True)


@pytest.mark.parametrize(
    "header",
    [
        "Forwarded",
        "X-Forwarded-For",
        "X-Forwarded-Host",
        "X-Forwarded-Proto",
        "X-Real-IP",
        "Via",
        "x-forwarded-for",
    ],
)
def test_a_proxied_request_may_not_even_from_a_loopback_socket(header):
    """Tailscale serve and any reverse proxy on this computer connect from 127.0.0.1."""
    assert not access.desktop_client(request(headers={header: "203.0.113.9"}), True)


def test_a_request_on_a_plugins_listener_may_not():
    assert not access.desktop_client(request(listener="tailscale"), True)


@pytest.mark.parametrize("peer", ["", None, "/run/user/1000/nova/proxy.sock", "not an address"])
def test_a_unix_socket_or_unreadable_peer_may_not(peer):
    assert not access.desktop_client(request(peer=peer), True)


def test_no_transport_and_no_request_may_not():
    bare = SimpleNamespace(transport=None, headers={}, host="localhost:8180", get=lambda *a: None)
    assert not access.desktop_client(bare, True)
    assert not access.desktop_client(None, True)


# ---------------------------------------------------------------- the session's settings


@pytest.fixture
def knobs(monkeypatch, cfg):
    server_args(monkeypatch)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    return cfg


def desktop_of(req, ck=None):
    from speakrail.harness.cascade import Cfg

    return server.micro_cfg({"ck": ck} if ck else {}, Cfg(), req).desktop


def test_the_session_of_a_local_page_with_the_key_may_act_on_the_desktop(knobs):
    assert desktop_of(request(), KEY) is True


def test_the_session_of_a_local_page_without_the_key_may_not(knobs):
    assert desktop_of(request()) is False


def test_the_session_of_a_remote_page_with_the_right_key_may_not(knobs):
    assert desktop_of(request(peer="198.51.100.20"), KEY) is False
    assert desktop_of(request(peer="203.0.113.30", host="nova.ts.net"), KEY) is False


def test_with_no_key_required_a_local_page_may_and_a_remote_one_still_may_not(knobs):
    knobs(require_key=False)
    assert desktop_of(request()) is True
    assert desktop_of(request(peer="198.51.100.20")) is False
    assert desktop_of(request(headers={"X-Forwarded-For": "203.0.113.4"})) is False


def test_a_session_made_without_a_request_may_not():
    from speakrail.harness.session import MicroCfg

    assert MicroCfg().desktop is False

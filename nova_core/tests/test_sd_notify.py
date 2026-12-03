"""Nova: `speakrail run` tells systemd (Type=notify, scripts/amd/nova.service.in) when it is
ready and when it stops."""

import inspect
import socket

import pytest
from speakrail import run


@pytest.fixture
def notify_socket(tmp_path, monkeypatch):
    """a datagram socket where systemd's would be, and NOTIFY_SOCKET naming it"""
    path = tmp_path / "notify"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.bind(str(path))
    s.settimeout(2)
    monkeypatch.setenv("NOTIFY_SOCKET", str(path))
    yield s
    s.close()


def test_sd_notify_sends_the_state_to_the_socket(notify_socket):
    assert run.sd_notify("READY=1") is True
    assert notify_socket.recv(64) == b"READY=1"


def test_sd_notify_without_systemd_does_nothing(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert run.sd_notify("READY=1") is False


def test_sd_notify_to_a_socket_that_is_gone_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "gone"))
    assert run.sd_notify("STOPPING=1") is False


def test_sd_notify_reaches_an_abstract_socket(monkeypatch):
    """systemd may name an abstract socket, written with a leading @"""
    name = f"nova-test-notify-{id(monkeypatch)}"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind("\0" + name)
        s.settimeout(2)
        monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
        assert run.sd_notify("READY=1") is True
        assert s.recv(64) == b"READY=1"


def test_run_says_ready_at_the_ready_line_and_stopping_first_on_the_way_out():
    """READY=1 right after READY_LINE (the UI answers, the stack is READY), STOPPING=1 first in
    the shutdown; read in the source, as test_run.py (it starts stub engines) is not in the check"""
    src = inspect.getsource(run.main)
    ready_line = src.index("service.READY_LINE")
    next_statement = src.index("\n", src.index("\n", ready_line) + 1)
    assert 'sd_notify("READY=1")' in src[ready_line:next_statement]
    assert '    finally:\n        sd_notify("STOPPING=1")\n' in src

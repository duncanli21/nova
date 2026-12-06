"""POST /api/dictate (harness/dictation.py route) and `novactl.sh dictate`: what a key binding
calls. The route sends the edge to the open page's session, only for this computer's own keyed
client; novactl turns the words into that request, with a fake curl."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import make_mocked_request
from speakrail.harness import dictation

ROOT = Path(__file__).resolve().parent.parent
NOVACTL = ROOT / "scripts" / "amd" / "novactl.sh"
KEY = "a-long-enough-test-key-0123456789"


class Sess:
    def __init__(self):
        self.events, self.switch_calls = [], []
        self.dictation = SimpleNamespace(control=self._control)

    async def _control(self, edge, cleanup=None):
        self.switch_calls.append((edge, cleanup))

    def send(self, obj):
        self.events.append(obj)


@pytest.fixture
def sessions(monkeypatch):
    monkeypatch.setattr(dictation, "SESSIONS", [])
    return dictation.SESSIONS


@pytest.fixture
def keyed(monkeypatch, cfg):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    cfg(dictation=True)


def call(query, *, peer="127.0.0.1", host="127.0.0.1:8080", headers=None):
    tr = Mock()
    tr.get_extra_info.return_value = (peer, 50000)
    req = make_mocked_request(
        "POST", "/api/dictate?" + query, headers={"Host": host, **(headers or {})}, transport=tr
    )
    res = asyncio.run(dictation.route(req))
    return res.status, json.loads(res.text)


def test_the_down_edge_reaches_the_open_session(keyed, sessions):
    s = Sess()
    sessions.append(s)
    assert call(f"edge=down&ck={KEY}")[0] == 200
    assert s.switch_calls == [("down", None)]


def test_the_key_may_come_in_a_header_and_cleanup_off_is_passed_on(keyed, sessions):
    s = Sess()
    sessions.append(s)
    assert call("edge=up&cleanup=0", headers={"X-Access-Key": KEY})[0] == 200
    assert s.switch_calls == [("up", False)]


def test_no_key_is_refused(keyed, sessions):
    s = Sess()
    sessions.append(s)
    status, body = call("edge=down")
    assert status == 403 and body["ok"] is False and s.switch_calls == []


def test_a_remote_client_with_the_key_is_refused(keyed, sessions):
    s = Sess()
    sessions.append(s)
    assert call(f"edge=down&ck={KEY}", peer="198.51.100.20")[0] == 403
    assert call(f"edge=down&ck={KEY}", headers={"X-Forwarded-For": "203.0.113.9"})[0] == 403
    assert s.switch_calls == []


def test_switched_off_says_how_to_turn_it_on(keyed, sessions, cfg):
    cfg(dictation=False)
    status, body = call(f"edge=down&ck={KEY}")
    assert status == 409 and "enabled = true" in body["message"]


def test_no_open_page_says_so(keyed, sessions):
    status, body = call(f"edge=down&ck={KEY}")
    assert status == 409 and "page" in body["message"]


def test_a_bad_edge_is_a_400(keyed, sessions):
    sessions.append(Sess())
    assert call(f"edge=sideways&ck={KEY}")[0] == 400


# ---------------------------------------------------------------- novactl.sh dictate


def novactl(tmp_path, *args, reply='{"ok": true, "message": "down"}', key=KEY):
    fakes = tmp_path / "fakes"
    fakes.mkdir(exist_ok=True)
    curl = fakes / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/curl-args"\n'
        'for a in "$@"; do case $a in @*) cat "${a#@}"'
        f' > "{tmp_path}/curl-header" ;; esac; done\n'
        f"echo '{reply}'\n"
    )
    curl.chmod(0o755)
    env = {
        "PATH": f"{fakes}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "NOVA_HOME": str(tmp_path / "home"),
        "NOVACTL_PYTHON": sys.executable,
    }
    if key:
        env["SPEAKRAIL_ACCESS_KEY"] = key
    return subprocess.run(
        ["bash", str(NOVACTL), "dictate", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_novactl_dictate_posts_the_edge_without_the_key_in_the_arguments(tmp_path):
    r = novactl(tmp_path, "down")
    assert r.returncode == 0, r.stderr
    args = (tmp_path / "curl-args").read_text()
    assert "/api/dictate?edge=down&cleanup=1" in args and "POST" in args
    assert KEY not in args  # nobody can list it from the process table
    assert KEY in (tmp_path / "curl-header").read_text()


def test_novactl_dictate_raw_turns_the_cleanup_off(tmp_path):
    assert novactl(tmp_path, "up", "--raw").returncode == 0
    assert "edge=up&cleanup=0" in (tmp_path / "curl-args").read_text()


def test_novactl_dictate_shows_the_servers_reason_and_fails(tmp_path):
    r = novactl(tmp_path, "down", reply='{"ok": false, "message": "Dictation is switched off."}')
    assert r.returncode == 1 and "Dictation is switched off." in r.stdout


def test_novactl_dictate_wants_an_edge(tmp_path):
    r = novactl(tmp_path, "sideways")
    assert r.returncode == 2 and "usage" in r.stdout

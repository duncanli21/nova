"""`[access] require_key`: the setting, what it does to the key check, and the refusal to run
without a key where anything but this computer can reach the page."""

import argparse
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import make_mocked_request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import server_args  # noqa: E402
from speakrail import config, run  # noqa: E402
from speakrail.harness import access, server, session  # noqa: E402

KEY = "right-key"


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)


# ---------------------------------------------------------------- the setting


def test_the_key_is_required_by_default():
    assert config.load(env={}).require_key is True


def test_nova_toml_can_switch_the_requirement_off(tmp_path):
    (tmp_path / "nova.toml").write_text("[access]\nrequire_key = false\n")
    assert config.load(env={"NOVA_HOME": str(tmp_path)}).require_key is False


def test_the_environment_beats_nova_toml(tmp_path):
    (tmp_path / "nova.toml").write_text("[access]\nrequire_key = false\n")
    env = {"NOVA_HOME": str(tmp_path), "NOVA_REQUIRE_KEY": "1"}
    assert config.load(env=env).require_key is True


@pytest.mark.parametrize(
    ("text", "required"),
    [("0", False), ("off", False), (" False ", False), ("", True), ("flase", True), ("1", True)],
)
def test_only_a_word_that_says_off_drops_the_requirement(tmp_path, text, required):
    env = {"NOVA_HOME": str(tmp_path), "NOVA_REQUIRE_KEY": text}
    assert config.load(env=env).require_key is required


def test_a_value_that_is_not_true_or_false_is_refused_naming_the_key(tmp_path):
    (tmp_path / "nova.toml").write_text('[access]\nrequire_key = "no"\n')
    with pytest.raises(ValueError, match=r"access\.require_key must be bool"):
        config.load(env={"NOVA_HOME": str(tmp_path)})


def test_the_drawer_cannot_change_it():
    assert "require_key" not in config.LIVE_SETTINGS


# ---------------------------------------------------------------- what it does to the check


def test_with_the_key_required_nothing_changes(keyed, cfg):
    cfg(require_key=True)
    assert access.check_key(KEY) is True
    assert access.check_key("wrong") is False
    assert access.check_key(None) is False


def req(host="localhost:8080", **headers):
    return make_mocked_request("GET", "/api/state", headers={"Host": host, **headers})


def test_without_the_requirement_a_plain_local_page_is_trusted(keyed, cfg):
    cfg(require_key=False)
    for host in ("localhost:8080", "127.0.0.1:8080", "[::1]:8080"):
        assert access.check_key(None, req(host)) is True
        assert access.check_key("wrong", req(host)) is True


def test_a_plain_local_page_is_trusted_even_with_no_key_configured(monkeypatch, cfg):
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    cfg(require_key=False)
    assert access.check_key(None, req()) is True


def test_a_check_with_no_request_never_takes_the_open_road(keyed, cfg):
    cfg(require_key=False)
    assert access.check_key(None) is False
    assert access.check_key(KEY) is True


def test_a_request_that_names_another_host_is_not_trusted_even_with_a_matching_origin(keyed, cfg):
    """DNS rebinding: a site's name resolves to this machine and its Origin equals its Host"""
    cfg(require_key=False)
    page = req("rebind.example:8080", Origin="http://rebind.example:8080")
    assert access.check_key(None, page) is False
    assert access.check_key(KEY, page) is True  # the key still works


@pytest.mark.parametrize(
    "header",
    [
        {"X-Forwarded-For": "203.0.113.9"},
        {"x-forwarded-host": "nova.example"},
        {"X-Forwarded-Proto": "https"},
        {"Forwarded": "for=203.0.113.9"},
    ],
)
def test_a_proxied_request_is_not_trusted(keyed, cfg, header):
    cfg(require_key=False)
    assert access.check_key(None, req(**header)) is False


def test_the_key_required_ignores_the_open_road(keyed, cfg):
    cfg(require_key=True)
    assert access.check_key(None, req()) is False


def test_the_drawer_follows_the_same_rule(keyed, cfg):
    from speakrail.harness import drawer

    cfg(require_key=False)
    assert drawer._denied(req()) is None
    rebound = drawer._denied(req("rebind.example", Origin="http://rebind.example"))
    assert rebound is not None and rebound.status == 401
    assert drawer._denied(req(**{"X-Forwarded-For": "203.0.113.9"})).status == 401


def test_a_session_is_trusted_without_a_key_only_when_the_requirement_is_off(
    keyed, cfg, monkeypatch
):
    server_args(monkeypatch)
    cfg(require_key=True)
    assert server.micro_cfg({}, server.session_cfg({}), req()).trusted is False
    cfg(require_key=False)
    micro = server.micro_cfg({}, server.session_cfg({}), req())
    assert micro.trusted is True and micro.adopt_tasks is True


def test_a_websocket_session_through_a_rebinding_host_or_a_proxy_is_untrusted(
    keyed, cfg, monkeypatch
):
    server_args(monkeypatch)
    cfg(require_key=False)
    for page in (
        req("rebind.example:8080", Origin="http://rebind.example:8080"),
        req(**{"X-Forwarded-For": "203.0.113.9"}),
    ):
        assert server.micro_cfg({}, server.session_cfg({}), page).trusted is False


def test_the_public_api_session_stays_untrusted_when_the_requirement_is_off(
    keyed, cfg, monkeypatch
):
    cfg(require_key=False)
    server_args(monkeypatch)
    built = []
    monkeypatch.setattr(
        session, "MicroSession", lambda cfg, hub, send, log_dir=None, mcfg=None: built.append(mcfg)
    )
    server.make_live_session(lambda *_: None, default_tools=True)
    assert [m.trusted for m in built] == [False]


# ---------------------------------------------------------------- loopback only


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost", "LocalHost", "::ffff:127.0.0.1"]
)
def test_loopback_hosts_may_run_without_a_key(host):
    access.check_binding(host, require_key=False)


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",
        "::",
        "",
        "192.0.2.7",
        "198.51.100.4",
        "nova.example",
        "127.0.0.1.example",
        "localhost.example",
    ],
)
def test_any_other_host_is_refused_without_a_key(host):
    with pytest.raises(ValueError, match=r"access\.require_key"):
        access.check_binding(host, require_key=False)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.7", "127.0.0.1"])
def test_a_required_key_never_refuses_any_host(host):
    access.check_binding(host, require_key=True)


def test_the_refusal_names_the_setting_and_what_to_do_and_never_the_key(keyed):
    with pytest.raises(ValueError) as refused:
        access.check_binding("0.0.0.0", require_key=False)
    text = str(refused.value)
    assert "access.require_key" in text and "stack.ui_host" in text and "0.0.0.0" in text
    assert KEY not in text


def args():
    return argparse.Namespace(
        config=None, force=False, use_installed=False, set=None, param=None, no_bench=True
    )


def test_speakrail_run_refuses_with_exit_1_before_anything_starts(keyed, cfg, monkeypatch, capsys):
    cfg(require_key=False, ui_host="0.0.0.0")
    monkeypatch.setattr(run.service, "find", lambda: None)

    def never(*_a, **_k):
        raise AssertionError("went on to set up the engines")

    monkeypatch.setattr(run, "setup", never)
    assert run.main(args()) == 1  # 1 is setup to fix; 2 would read as a busy GPU
    shown = capsys.readouterr()
    assert "access.require_key" in shown.out + shown.err
    assert KEY not in shown.out + shown.err


def test_the_harness_refuses_with_exit_1_when_started_on_a_wider_host(
    keyed, cfg, monkeypatch, capsys
):
    from aiohttp import web

    def never_serve(*_a, **_k):
        raise AssertionError("a server was built where the check should have refused")

    # A regression must fail fast here, not bind every interface and hang the run.
    monkeypatch.setattr(web, "Application", never_serve)
    monkeypatch.setattr(web, "run_app", never_serve)
    cfg(require_key=False)
    monkeypatch.setattr(server, "ARGS", None)
    monkeypatch.setattr(sys, "argv", ["server", "--stub", "--host", "0.0.0.0"])
    with pytest.raises(SystemExit) as stopped:
        server.main()
    assert stopped.value.code == 1  # not argparse's 2
    shown = capsys.readouterr()
    assert "access.require_key" in shown.out + shown.err
    assert KEY not in shown.out + shown.err


# ---------------------------------------------------------------- the key's length


def test_a_key_of_24_characters_or_more_is_accepted(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "k" * access.MIN_KEY_CHARS)
    access.check_key_strength(True)


@pytest.mark.parametrize("key", ["", "   ", "tiny-key", "k" * (access.MIN_KEY_CHARS - 1)])
def test_a_short_or_empty_key_is_a_setup_error_that_says_how_to_make_one(monkeypatch, key):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", key)
    with pytest.raises(ValueError) as refused:
        access.check_key_strength(True)
    assert "token_urlsafe(32)" in str(refused.value)
    assert key.strip() == "" or key not in str(refused.value)


def test_no_key_at_all_is_a_setup_error_when_a_key_is_required(monkeypatch):
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    with pytest.raises(ValueError):
        access.check_key_strength(True)


def test_nothing_is_asked_of_the_key_when_it_is_not_required(monkeypatch):
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    access.check_key_strength(False)


def test_speakrail_run_exits_1_for_a_short_key_before_anything_starts(
    keyed, cfg, monkeypatch, capsys
):
    cfg(require_key=True)
    monkeypatch.setattr(run.service, "find", lambda: None)

    def never(*_a, **_k):
        raise AssertionError("went on to set up the engines")

    monkeypatch.setattr(run, "setup", never)
    assert run.main(args()) == 1
    shown = capsys.readouterr()
    assert "token_urlsafe(32)" in shown.out + shown.err
    assert KEY not in shown.out + shown.err


def test_the_harness_exits_1_for_a_short_key(keyed, cfg, monkeypatch, capsys):
    from aiohttp import web

    def never_serve(*_a, **_k):
        raise AssertionError("a server was built with a weak key")

    monkeypatch.setattr(web, "Application", never_serve)
    cfg(require_key=True)
    monkeypatch.setattr(server, "ARGS", None)
    monkeypatch.setattr(sys, "argv", ["server", "--stub"])
    with pytest.raises(SystemExit) as stopped:
        server.main()
    assert stopped.value.code == 1
    assert KEY not in capsys.readouterr().out


def test_the_harness_starts_on_loopback_without_a_key(keyed, cfg, monkeypatch):
    from aiohttp import web

    cfg(require_key=False)
    monkeypatch.setattr(server, "ARGS", None)
    monkeypatch.setattr(sys, "argv", ["server", "--stub", "--host", "127.0.0.1"])

    class Built(Exception):
        pass

    def stop(*_a, **_k):
        raise Built

    monkeypatch.setattr(web, "Application", stop)
    with pytest.raises(Built):
        server.main()


def test_the_server_keeps_no_request_log_since_an_old_page_could_have_a_key_in_its_address(
    keyed, cfg, monkeypatch
):
    from aiohttp import web

    cfg(require_key=False)  # the made-up key here is short; this is not about its length

    seen = {}
    monkeypatch.setattr(server, "ARGS", None)
    monkeypatch.setattr(sys, "argv", ["server", "--stub"])
    monkeypatch.setattr(web, "run_app", lambda app, **kw: seen.update(kw))
    server.main()
    assert "access_log" in seen and seen["access_log"] is None


def test_the_drawer_takes_the_key_in_either_header(keyed, cfg):
    from speakrail.harness import drawer

    cfg(require_key=True)
    for header in ("X-Access-Key", "X-Nova-Key"):
        assert drawer._denied(req(**{header: KEY})) is None
    assert drawer._denied(req(**{"X-Access-Key": "wrong"})).status == 401


@pytest.mark.parametrize("header", ["X-Real-IP", "x-real-ip", "Via"])
def test_a_request_with_a_proxy_header_is_not_trusted_either(keyed, cfg, header):
    cfg(require_key=False)
    assert access.check_key(None, req(**{header: "203.0.113.9"})) is False

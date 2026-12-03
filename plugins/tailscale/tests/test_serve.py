"""`tailscale serve` as the plugin runs it: the exact commands, what its status JSON says, and
what is refused without running anything.

Every call goes to a fake program in the test's own folder, never the real tailscale.
"""

import json
from types import SimpleNamespace

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import FakeContext, load_plugin

from .conftest import FOLDER, HOST, socket_of

FAKE = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).resolve().parent
with (here / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
out, err, code = here / "stdout", here / "stderr", here / "exit"
sys.stdout.write(out.read_text() if out.exists() else "")
sys.stderr.write(err.read_text() if err.exists() else "")
sys.exit(int(code.read_text().strip()) if code.exists() else 0)
"""


@pytest.fixture
def fake(tmp_path):
    """the fake program, what it was asked, and the answer it gives next"""
    folder = tmp_path / "bin"
    folder.mkdir()
    binary = folder / "tailscale"
    binary.write_text(FAKE, encoding="utf-8")
    binary.chmod(0o755)

    def calls():
        log = folder / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def answer(payload, code=0, stderr=""):
        (folder / "stdout").write_text(json.dumps(payload), encoding="utf-8")
        (folder / "exit").write_text(str(code), encoding="utf-8")
        (folder / "stderr").write_text(stderr, encoding="utf-8")

    return SimpleNamespace(binary=str(binary), calls=calls, answer=answer, folder=folder)


def served(target, host=HOST, funnel=False, extra=None):
    handlers = {"/": {"Proxy": target}, **(extra or {})}
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {f"{host}:443": {"Handlers": handlers}},
        "AllowFunnel": {f"{host}:443": funnel},
    }


def config_of(fake, **more):
    return {"binary": fake.binary, "hostname": HOST, **more}


@pytest.fixture
def plugin(fake, tmp_path):
    return load_plugin(FOLDER, config=config_of(fake), data_dir=tmp_path / "data")


@pytest.fixture
def command_ctx(fake, tmp_path):
    return FakeContext.for_plugin(FOLDER, config=config_of(fake), data_dir=tmp_path / "data")


def run_command(plugin, name, args, ctx):
    return plugin.commands[name].fn(ctx, args)


def test_serve_on_refuses_while_funnel_is_on(plugin, fake, command_ctx, capsys):
    """Funnel would put the page (and its untrusted voice, and /v1/live) on the internet."""
    fake.answer(served(f"unix:{socket_of(command_ctx)}", funnel=True))
    assert run_command(plugin, "serve", ["on"], command_ctx) == 1
    assert [call[1] for call in fake.calls()] == ["status"]  # nothing was changed
    assert "funnel" in capsys.readouterr().out.lower()


def test_serve_on_points_serve_at_the_plugins_own_socket(plugin, fake, command_ctx):
    assert run_command(plugin, "serve", ["on"], command_ctx) == 0
    assert fake.calls() == [
        ["serve", "status", "--json"],  # read first: Funnel on means refuse
        ["serve", "--bg", "--https=443", f"unix:{socket_of(command_ctx)}"],
        ["serve", "status", "--json"],
    ]


def test_no_command_ever_names_funnel_or_sudo(plugin, fake, command_ctx):
    fake.answer(served(f"unix:{socket_of(command_ctx)}"))
    run_command(plugin, "serve", ["on"], command_ctx)
    run_command(plugin, "status", [], command_ctx)
    run_command(plugin, "serve", ["off"], command_ctx)
    words = [word for call in fake.calls() for word in call]
    assert "funnel" not in words
    assert not any("sudo" in word for word in words)


def test_the_funnel_word_is_refused_without_running_anything(plugin, fake, command_ctx, capsys):
    assert run_command(plugin, "serve", ["funnel"], command_ctx) == 2
    assert "never exposes" in capsys.readouterr().out
    assert fake.calls() == []


def test_serve_off_resets_only_when_its_own_handler_is_all_there_is(plugin, fake, command_ctx):
    fake.answer(served(f"unix:{socket_of(command_ctx)}"))
    assert run_command(plugin, "serve", ["off"], command_ctx) == 0
    assert fake.calls()[1:] == [["serve", "reset"], ["serve", "status", "--json"]]


def test_serve_off_refuses_to_wipe_other_handlers(plugin, fake, command_ctx, capsys):
    fake.answer(served("http://127.0.0.1:8180"))
    assert run_command(plugin, "serve", ["off"], command_ctx) == 1
    assert ["serve", "reset"] not in fake.calls()
    assert "will not wipe" in capsys.readouterr().out


def test_status_prints_the_url_and_whether_the_socket_is_the_target(
    plugin, fake, command_ctx, capsys
):
    fake.answer(served(f"unix:{socket_of(command_ctx)}"))
    assert run_command(plugin, "status", [], command_ctx) == 0
    out = capsys.readouterr().out
    assert f"serve: on https://{HOST}" in out
    assert "tailnet only" in out


def test_status_says_when_serve_only_reaches_the_port(plugin, fake, command_ctx, capsys):
    fake.answer(served("http://127.0.0.1:8180"))
    assert run_command(plugin, "status", [], command_ctx) == 0
    assert "no login trust" in capsys.readouterr().out


def test_status_reports_funnel_when_it_is_on(plugin, fake, command_ctx, capsys):
    fake.answer(served(f"unix:{socket_of(command_ctx)}", funnel=True))
    assert run_command(plugin, "status", [], command_ctx) == 0
    assert "funnel: on" in capsys.readouterr().out


def test_status_says_how_to_set_the_operator(plugin, fake, command_ctx, capsys):
    fake.answer({}, code=1, stderr="Access denied: serve is not enabled for this user")
    assert run_command(plugin, "status", [], command_ctx) == 1
    assert "sudo tailscale set --operator=$USER" in capsys.readouterr().out


def test_status_never_prints_the_programs_own_text(plugin, fake, command_ctx, capsys):
    fake.answer(served(f"unix:{socket_of(command_ctx)}"))
    run_command(plugin, "status", [], command_ctx)
    out = capsys.readouterr().out
    assert "Handlers" not in out and "AllowFunnel" not in out


def test_the_panel_shows_the_serve_state(plugin, fake, tmp_path):
    fake.answer(served(f"unix:{tmp_path / 'data' / 'ingress' / 'ingress.sock'}"))
    ctx = FakeContext.for_plugin(FOLDER, config=config_of(fake), data_dir=tmp_path / "data")
    rows = plugin.panels["Tailscale"](ctx)
    assert [row["id"] for row in rows] == ["serve", "trust"]
    assert rows[0]["actions"] == ["serve_off"]
    assert "on https://" in rows[0]["text"]


def test_the_panel_offers_to_turn_it_on_when_off(plugin, fake, tmp_path):
    fake.answer({"Web": {}, "TCP": {}})
    ctx = FakeContext.for_plugin(FOLDER, config=config_of(fake), data_dir=tmp_path / "data")
    rows = plugin.panels["Tailscale"](ctx)
    assert rows[0]["text"] == "Serve: off"
    assert rows[0]["actions"] == ["serve_on"]


def test_a_missing_program_is_why_it_does_not_load(tmp_path):
    with pytest.raises(PluginError) as raised:
        load_plugin(
            FOLDER, config={"binary": str(tmp_path / "missing")}, data_dir=tmp_path / "data"
        )
    assert "not found" in str(raised.value)


def test_the_hostname_must_be_a_tailnet_name(tmp_path, fake_binary):
    with pytest.raises(PluginError) as raised:
        load_plugin(
            FOLDER, config={"binary": fake_binary, "hostname": "https://elsewhere.example/"}
        )
    assert "tailnet name" in str(raised.value)


def test_it_declares_no_tools_and_is_off_by_default(tmp_path, fake_binary):
    import tomllib

    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert "enabled" not in manifest["config"]
    plugin = load_plugin(FOLDER, config={"binary": fake_binary}, data_dir=tmp_path / "data")
    assert plugin.tools == {}


def test_status_never_describes_a_handler_that_is_not_ours():
    """A host we did not set is not ours: report nothing of it rather than its first entry."""
    from plugins.tailscale.serve import read_status

    data = {
        "Web": {"other.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9000"}}}}
    }
    status = read_status(data, "unix:/run/ours.sock", "")
    assert status.url == "" and status.target == "" and status.ours is False
    assert status.others == ("http://127.0.0.1:9000",)


def test_status_says_when_the_site_served_is_not_ours(plugin, fake, command_ctx, capsys):
    fake.answer(
        {
            "Web": {
                "other.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9000"}}}
            }
        }
    )
    run_command(plugin, "status", [], command_ctx)
    out = capsys.readouterr().out
    assert "another site" in out and "https://other" not in out

"""No silent change of hosted provider, through the server's own start path: on_startup reads
nova.toml from the home, and neither the old SPEAKRAIL_FRONTIER nor FIREWORKS_API_KEY alone fills
the frontier slot. A page session with the access key and an API session with the default tools
are asked; ask_frontier is called by name, and nothing reaches Fireworks or a Hermes child."""

import asyncio
import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import FakeHttp, Live, client_sessions, no_sockets, server_args  # noqa: E402
from speakrail import plugins  # noqa: E402
from speakrail.harness import async_results, drawer, handoffs, server  # noqa: E402
from speakrail.harness import session as MS  # noqa: E402

SHIPPED = Path(__file__).resolve().parents[1] / "plugins"
KEY = "fw-test-marker-5c0e"  # stands in for FIREWORKS_API_KEY; not shaped like a real key
ACCESS = "access-test-marker-5c0e"
CALL = SimpleNamespace(held=False, turn=SimpleNamespace(id=7))
NOW_EITHER = "[plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true"
OLD_NAMED = f"SPEAKRAIL_FRONTIER (now {NOW_EITHER})"


@pytest.fixture
def home(tmp_path, monkeypatch, cfg):
    """a temp home whose nova.toml the test writes; a stand-in `hermes` that counts its runs"""
    folder = tmp_path / "home"
    folder.mkdir()
    cfg(
        home=str(folder),
        plugin_data_dir=str(tmp_path / "data"),
        plugin_dirs=str(SHIPPED),
        sessions_dir="",
    )
    monkeypatch.setenv("NOVA_HOME", str(folder))
    for name in ("NOVA_CONFIG", "SPEAKRAIL_CONFIG", "SPEAKRAIL_FRONTIER", "FIREWORKS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", ACCESS)
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(handoffs, "_registry", None)
    runs = tmp_path / "hermes-runs"
    stand_in = tmp_path / "bin" / "hermes"
    stand_in.parent.mkdir()
    stand_in.write_text(f"#!/bin/sh\necho run >> '{runs}'\nexit 1\n", encoding="utf-8")
    stand_in.chmod(0o755)
    sockets = no_sockets(monkeypatch)
    http = client_sessions(monkeypatch, FakeHttp({}))
    yield SimpleNamespace(tmp=tmp_path, folder=folder, http=http, runs=runs, hermes=stand_in)
    plugins.activate(plugins.Registry())
    assert sockets == []


def start_and_ask(home, monkeypatch, capsys, toml):
    """on_startup with this nova.toml -> (its printed lines, {session kind: (declared, result)});
    the server is cleaned up and every session closed in a finally"""
    (home.folder / "nova.toml").write_text(toml, encoding="utf-8")
    server_args(monkeypatch)
    capsys.readouterr()

    async def go():
        await server.on_startup(None)
        lines = capsys.readouterr().out.splitlines()
        built = []
        real = MS.MicroSession
        monkeypatch.setattr(
            MS, "MicroSession", lambda cfg, hub, send, log_dir=None, mcfg=None: built.append(mcfg)
        )
        server.make_live_session(lambda *_: None, default_tools=True)
        monkeypatch.setattr(MS, "MicroSession", real)
        kinds = {
            "page+key": server.micro_cfg({"ck": ACCESS}, SimpleNamespace(silence_ms=1000)),
            "api+default": built[0],
        }
        asked = {}
        try:
            for kind, mcfg in kinds.items():
                given = dataclasses.fields(mcfg)
                fields = {f.name: getattr(mcfg, f.name) for f in given if f.name != "bias"}
                lv = Live(home.tmp / f"s-{kind}", **fields)
                try:
                    names = [t["function"]["name"] for t in lv.s.decls]
                    result = await lv.s._run_tool(CALL, "ask_frontier", {"question": "q1"})
                    asked[kind] = ("ask_frontier" in names, result)
                finally:
                    await lv.s.close()
        finally:
            await server.on_cleanup(None)
        return lines, asked

    return asyncio.run(go())


def assert_no_frontier(home, asked):
    assert plugins.current().built_slots.get("frontier") is None
    assert not server.frontier_offered()
    for kind, (declared, result) in asked.items():
        assert not declared, kind
        assert "task_id" not in result, kind
    assert home.http.requests == []  # no Fireworks request, ever
    assert not home.runs.exists()  # no Hermes child


def test_the_old_variable_with_the_key_and_no_tables_fills_no_frontier_at_start_up(
    home, monkeypatch, capsys
):
    monkeypatch.setenv("SPEAKRAIL_FRONTIER", "hermes")
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    lines, asked = start_and_ask(home, monkeypatch, capsys, "")
    assert_no_frontier(home, asked)
    (moved,) = [line for line in lines if "no longer read" in line]
    assert OLD_NAMED in moved
    assert KEY not in "\n".join(lines)


def test_the_key_alone_fills_no_frontier_at_start_up(home, monkeypatch, capsys):
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    lines, asked = start_and_ask(home, monkeypatch, capsys, "")
    assert_no_frontier(home, asked)
    assert [line for line in lines if "FIREWORKS_API_KEY is set" in line] != []
    assert KEY not in "\n".join(lines)


def test_the_old_variable_with_the_hermes_table_and_frontier_off_starts_no_frontier(
    home, monkeypatch, capsys
):
    """the key is set too: the slot left free by hermes is never taken by Fireworks either"""
    monkeypatch.setenv("SPEAKRAIL_FRONTIER", "hermes")
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    toml = f'[plugins.hermes]\nenabled = true\ncommand = "{home.hermes}"\n'
    lines, asked = start_and_ask(home, monkeypatch, capsys, toml)
    assert [(s.name, s.state) for s in plugins.current().statuses if s.name == "hermes"] == [
        ("hermes", "on")
    ]
    assert_no_frontier(home, asked)
    (moved,) = [line for line in lines if "no longer read" in line]
    assert OLD_NAMED in moved

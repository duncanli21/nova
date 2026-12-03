"""The server's own start-up and clean-up (`on_startup`, `on_cleanup`) in stub mode against an
empty home: they write nothing under it, open no connection and start no child process. The
guards are those of the golden child in test_prompt_golden.py, set in this process."""

import asyncio
import dataclasses
import json
import os
import socket
import stat
import subprocess
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import handoffs, server


@pytest.fixture
def attempts(monkeypatch):
    """every connection or child process tried while the fixture is on; each one also raises"""
    seen: list[str] = []

    def blocked(what):
        def refuse(*args, **kwargs):
            seen.append(what)
            raise AssertionError(what + " is not allowed at start-up")

        return refuse

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, blocked("socket." + name))
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, blocked("socket." + name))
    monkeypatch.setattr(subprocess.Popen, "__init__", blocked("subprocess.Popen"))
    for name in ("system", "posix_spawn", "fork", "execv"):
        monkeypatch.setattr(os, name, blocked("os." + name))
    for name in ("create_subprocess_exec", "create_subprocess_shell"):
        monkeypatch.setattr(asyncio, name, blocked("asyncio." + name))
        monkeypatch.setattr(asyncio.subprocess, name, blocked("asyncio.subprocess." + name))
    return seen


@pytest.fixture
def empty_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVA_HOME", str(home))
    changed = dataclasses.replace(
        config.CFG,
        home=str(home),
        plugin_data_dir=str(home / "plugin_data"),
        tasks_file=str(home / "tasks.json"),
    )
    monkeypatch.setattr(config, "CFG", changed)
    monkeypatch.setattr(server, "HUB", None)  # a real start-up would build the engines here
    # the old hand-off flags as parsed when none is given: the start-up notice reads them
    flags = {"claude": False, "claude_model": None, "claude_mode": None, "claude_cwd": None}
    flags["frontier"] = None
    monkeypatch.setattr(server, "ARGS", SimpleNamespace(stub=True, host="h", port=0, **flags))
    yield home
    plugins.activate(plugins.Registry())


def test_a_start_and_a_clean_up_in_stub_mode_leave_an_empty_home(empty_home, attempts):
    async def scenario():
        await server.on_startup(None)
        await server.on_cleanup(None)

    asyncio.run(scenario())

    assert attempts == []
    assert list(empty_home.rglob("*")) == []
    assert server.HUB is None


def test_the_start_reads_the_tasks_file_and_the_clean_up_marks_what_still_runs(
    empty_home, attempts
):
    """a hand-off a crash left running is reported once, as stopped by a restart, to the first
    session that adopts its tool; one running at the clean-up is marked interrupted; the ids go
    on past the file's"""
    path = empty_home / "tasks.json"
    left = {"task_id": "c4", "tool": "claude_code", "label": "check the disk", "asked_in": "s"}
    left |= {"status": "running", "started": 1_700_000_000, "ended": None}
    path.write_text(json.dumps([left]), encoding="utf-8")
    notes = []

    async def scenario():
        await server.on_startup(None)
        registry = handoffs.task_registry()
        registry.attach("k", lambda *got: notes.append(got[:3]), adopts=True)
        registry.adopt("k", {"claude_code"})
        registry.adopt("k", {"claude_code"})
        new = registry.start(quiet, tool="claude_code", prefix="c", label="x", owner="k", limit_s=9)
        await server.on_cleanup(None)
        return new

    new = asyncio.run(scenario())
    assert attempts == []
    assert notes == [("claude_code", "c4", {"task_id": "c4", "error": "stopped by a restart"})]
    assert new == "c5"
    assert [(e["task_id"], e["status"]) for e in json.loads(path.read_text())] == [
        ("c4", "reported"),
        ("c5", "interrupted"),
    ]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def quiet(hooks):
    await asyncio.sleep(3600)


def test_registry_stops_even_when_a_server_stop_handler_raises(empty_home, attempts, monkeypatch):
    """`emit` catches a handler's error today; were one ever to get out of it (a core bug), the
    clean-up still stops the registry, so a hand-off still running ends with the server and is
    marked interrupted"""
    path = empty_home / "tasks.json"
    emit = plugins.emit

    async def emit_that_raises(event, *args):
        await emit(event, *args)
        if event == "server_stop":
            raise RuntimeError("a server_stop handler raised")

    async def scenario():
        await server.on_startup(None)
        registry = handoffs.task_registry()
        registry.attach("k", lambda *got: None, adopts=True)
        registry.start(quiet, tool="claude_code", prefix="c", label="x", owner="k", limit_s=9)
        monkeypatch.setattr(plugins, "emit", emit_that_raises)
        with pytest.raises(RuntimeError):
            await server.on_cleanup(None)
        return registry.running()

    still_running = asyncio.run(scenario())
    assert attempts == []
    assert still_running == []
    assert [(e["task_id"], e["status"]) for e in json.loads(path.read_text())] == [
        ("c1", "interrupted")
    ]

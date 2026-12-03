"""The hand-off fakes for an agent or frontier plugin's tests: a fake command-line program, a fake
HTTP client, an asyncio spy and a socket guard. Nothing here reaches a model, a real program or a
socket. `speakrail.plugin_api.testing` re-exports every public name, so import them from there."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import socket
import sys
import time
from pathlib import Path

HOLD_LIMIT_S = 30  # a held fake gives up by itself, so a failed test never leaves it running long
POLL_S = 0.02  # how often a wait here looks again

# The fake program, a Python script filled in by str.format: it records each run, then does what
# the test queued. A data file, not source: the script reads its own environment, and in core
# only config.py may.
_SCRIPT_FILE = Path(__file__).with_name("fake_program.txt")


def run(stdout="", stderr="", exit=0, hold=False, kid=False):
    """What one run of a FakeCLI does: hold (until release() or killed), then print stdout and
    stderr and exit. `kid`: a `sleep` in its process group, left running when the run ends (a
    program the run started)."""
    return {"stdout": stdout, "stderr": stderr, "exit": exit, "hold": hold, "kid": kid}


class FakeCLI:
    """A fake program `name` in its own folder under tmp_path; runs[i] is what run i does (the
    last one repeats). Each run appends what it saw to runs.jsonl: argv, stdin, the names of its
    environment variables and the values of those in `show_env`, pid, process group, cwd and
    niceness."""

    def __init__(self, tmp_path, name, *runs, show_env=()):
        self.dir = Path(tmp_path) / f"fake-{name}"
        self.dir.mkdir()
        self.bin = self.dir / name
        spec = {"runs": list(runs) or [run()], "show_env": list(show_env)}
        (self.dir / "spec.json").write_text(json.dumps({**spec, "hold_limit_s": HOLD_LIMIT_S}))
        script = _SCRIPT_FILE.read_text(encoding="utf-8")
        self.bin.write_text(script.format(python=sys.executable, name=name, here=str(self.dir)))
        self.bin.chmod(0o755)

    def on_path(self, monkeypatch):
        """First on PATH, for code that finds the program with shutil.which (the child inherits
        this PATH too)."""
        monkeypatch.setenv("PATH", str(self.dir), prepend=os.pathsep)
        return self

    def runs(self) -> list[dict]:
        f = self.dir / "runs.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def ran(self, n) -> list[dict]:
        """The runs, after checking that this fake (not the refusing stand-in, not a real
        program) ran exactly n times."""
        runs = self.runs()
        assert [r["argv"][0] for r in runs] == [str(self.bin)] * n
        return runs

    def release(self):
        """A held run goes on (prints and exits)."""
        (self.dir / "release").touch()

    def kill_leftovers(self):
        """Teardown: a failed test may have left a held run (and its sleep) behind, or a run
        stuck before its record."""
        for r in self.runs() + self.early():
            for pid in (r["pid"], r.get("kid")):
                if pid and alive(pid):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(pid, 9)

    def early(self) -> list[dict]:
        """What each run noted first, before reading stdin: {pid, fd0} (fd0: what its standard
        input is)."""
        return [json.loads(f.read_text()) for f in sorted(self.dir.glob("early-*.json"))]

    def terminated(self, pid) -> bool:
        """The run got SIGTERM (a SIGKILL leaves no note)."""
        return (self.dir / f"term-{pid}").exists()


def alive(pid) -> bool:
    """The process exists and is not a zombie."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, IndexError):
        return False


async def eventually(cond, timeout=5.0) -> bool:
    """cond() holds within timeout (polled while the event loop runs)."""
    t0 = time.monotonic()
    while not cond():
        if time.monotonic() - t0 > timeout:
            return False
        await asyncio.sleep(POLL_S)
    return True


def group_members(pgid: int) -> list[int]:
    """The pids still running in the process group `pgid` (a zombie is not running)."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            fields = Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == pgid and fields[0] != "Z":
                found.append(int(entry))
        except (OSError, IndexError, ValueError):
            continue
    return found


async def gone(*pids, timeout=3.0) -> bool:
    """Every pid has ended within timeout (the event loop runs meanwhile, so asyncio can reap its
    own child)."""
    t0 = time.monotonic()
    while any(alive(p) for p in pids if p):
        if time.monotonic() - t0 > timeout:
            return False
        await asyncio.sleep(POLL_S)
    return True


class FakeResponse:
    """A status, a JSON body, or a stream of server-sent lines (each `lines` item is written
    after `delay` seconds)."""

    def __init__(self, status=200, body=None, lines=(), delay=0.0):
        self.status, self.body, self.lines, self.delay = status, body, list(lines), delay

    async def json(self):
        return self.body

    async def text(self):
        if isinstance(self.body, str):  # an error page as the server wrote it
            return self.body
        return json.dumps(self.body) if self.body is not None else ""

    @property
    def content(self):
        async def gen():
            for line in self.lines:
                if self.delay:
                    await asyncio.sleep(self.delay)
                yield line.encode() + b"\n"

        return gen()


class _Call:
    def __init__(self, http, route, req):
        self.http, self.route, self.req = http, route, req

    async def __aenter__(self):
        r = self.route.pop(0) if isinstance(self.route, list) else self.route(self.req)
        r = await r if asyncio.iscoroutine(r) else r
        if isinstance(r, BaseException):  # a queued failure (a timeout, a dropped line)
            raise r
        return r

    async def __aexit__(self, *exc):
        return False


class FakeHttp:
    """A stand-in for aiohttp.ClientSession. Records every POST as {method, url, json, headers}
    (json copied as sent: the caller may change its dict after). routes: url suffix ->
    fn(request) -> FakeResponse (may be async), or a list of FakeResponse (or an exception to
    raise) answered in order. An unknown URL raises (no request ever leaves)."""

    def __init__(self, routes):
        self.routes, self.requests, self.closed = routes, [], False
        self.opened = []  # the keyword arguments of each aiohttp.ClientSession(...)

    def post(self, url, *, json=None, headers=None, **kw):
        req = {"method": "POST", "url": url, "json": copy.deepcopy(json)}
        req["headers"] = dict(headers or {})
        self.requests.append(req)
        route = next((v for k, v in self.routes.items() if url.endswith(k)), None)
        if route is None:
            raise AssertionError(f"FakeHttp: no route for {url}")
        return _Call(self, route, req)

    async def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


def client_sessions(monkeypatch, fake: FakeHttp) -> FakeHttp:
    """Every aiohttp.ClientSession(...) opened during the test is `fake`; what each was opened
    with goes to fake.opened."""
    import aiohttp

    def open_session(**kw):
        fake.opened.append(kw)
        return fake

    monkeypatch.setattr(aiohttp, "ClientSession", open_session)
    return fake


class AsyncioSpy:
    """Stands in for the `asyncio` a module imported (monkeypatch.setattr(module, "asyncio",
    spy)): the real asyncio except wait_for, which records the limit asked for, and sleep, which
    records the delay and returns at once. With `expire` set, a wait's limit runs out when
    expire() first holds (not by the clock): what it waited on is cancelled and TimeoutError
    raised, as when the real limit is reached, so a kill test needs no short limit."""

    def __init__(self, expire=None):
        self.expire, self.waits, self.sleeps = expire, [], []

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def wait_for(self, aw, timeout):
        self.waits.append(timeout)
        return asyncio.wait_for(aw, timeout) if self.expire is None else self._expire_when(aw)

    async def _expire_when(self, aw):
        task = asyncio.ensure_future(aw)
        try:
            t0 = time.monotonic()
            while not task.done() and not self.expire() and time.monotonic() - t0 < HOLD_LIMIT_S:
                await asyncio.sleep(POLL_S)
            if task.done():
                return task.result()
            raise TimeoutError
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def sleep(self, delay, result=None):
        self.sleeps.append(delay)
        await asyncio.sleep(0)
        return result


def no_sockets(monkeypatch) -> list:
    """Refuse (and record) every socket connect and name lookup for the rest of the test: the
    code under test catches every exception into a result, so the test asserts the returned list
    is empty at its end."""
    attempts = []

    def refused(what):
        def refuse(*args, **kwargs):
            attempts.append(what)
            raise AssertionError(what + " is not allowed in the hand-off tests")

        return refuse

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refused("socket." + name))
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, refused("socket." + name))
    return attempts

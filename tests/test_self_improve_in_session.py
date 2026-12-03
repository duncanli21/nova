"""The shipped self_improve plugin inside real sessions: its four tools and its announcements are
for sessions that presented the access key only. Core's own session, the plugin as it is in the
repository; the model, ASR and TTS are left out, and no job runs."""

import asyncio
import dataclasses
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import cascade
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "nova_plugins.self_improve"
TOOLS = ["improve_yourself", "improve_status", "improve_cancel", "improve_install"]
UNAVAILABLE = {"status": "unavailable"}
QUEUED = [
    {"job_id": "j1", "status": "installed", "say": "first", "next": "Tell the user."},
    {"job_id": "j2", "status": "rolled_back", "say": "second", "next": "Tell the user."},
]


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


def reply() -> SimpleNamespace:
    return SimpleNamespace(turn=SimpleNamespace(id=1, text=lambda: "hi"), held=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty temp home that core and the plugin are pointed at."""
    path = tmp_path / "home"
    path.mkdir()
    changed = dataclasses.replace(
        config.CFG, home=str(path), plugin_data_dir=str(path / "plugin_data")
    )
    monkeypatch.setattr(config, "CFG", changed)
    monkeypatch.setattr(ms, "CFG", changed)
    yield path
    plugins.activate(plugins.Registry())
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


@pytest.fixture
def self_improve(home, tmp_path):
    """the shipped plugin switched on, as the active registry, after the server's start (which
    builds the plugin's service before any session opens, as a running server has it)"""
    root = tmp_path / "plugins"
    shutil.copytree(
        ROOT / "plugins" / "self_improve",
        root / "self_improve",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    tables = {"self_improve": {"enabled": True}}
    registry = plugins.load([root], tables, reserved_tools=set(), context=plugins.app_context)
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)
    asyncio.run(plugins.emit("server_start"))
    assert sys.modules[f"{PACKAGE}.service"].current().ctx is not None
    return home / "plugin_data" / "self_improve"


def queue(data_dir: Path, items: list = QUEUED) -> None:
    """outcomes nobody was there to hear, waiting in the plugin's store"""
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "announce.json").write_text(json.dumps(items))


def waiting(data_dir: Path) -> list:
    path = data_dir / "announce.json"
    return json.loads(path.read_text()) if path.exists() else []


def make_session(tmp_path: Path, name: str, *, trusted: bool) -> ms.MicroSession:
    """a session with a log folder (so it may take announcements), with or without the key"""
    s = ms.MicroSession(
        cascade.Cfg(search="searxng"),
        Hub(),
        lambda event: None,
        log_dir=str(tmp_path / "sessions" / name),
        mcfg=ms.MicroCfg(bias={}, trusted=trusted),
    )
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    return s


async def start(s: ms.MicroSession) -> None:
    """What `start()` does for the plugins, without the decide loop that would empty `inq`."""
    s._plugins_started = True
    await plugins.emit_session("session_start", s.plugin_conversation)


def heard(s: ms.MicroSession) -> list:
    """the results the session was given to speak, in order"""
    return [item for item in s.inq if item[0] == "async"]


def test_guest_session_neither_hears_nor_takes_announcements(self_improve, tmp_path):
    queue(self_improve)

    async def main():
        guest = make_session(tmp_path, "guest-1", trusted=False)
        try:
            await start(guest)
            declared = [d["function"]["name"] for d in guest.decls]
            status = await guest._run_tool(reply(), "improve_status", {})
            guest_heard, still_waiting = heard(guest), waiting(self_improve)
        finally:
            await guest.close()
        keyed = make_session(tmp_path, "keyed-1", trusted=True)
        again = make_session(tmp_path, "keyed-2", trusted=True)
        try:
            await start(keyed)
            await start(again)
            return (
                declared,
                status,
                guest_heard,
                still_waiting,
                heard(keyed),
                heard(again),
                waiting(self_improve),
            )
        finally:
            await keyed.close()
            await again.close()

    declared, status, guest_heard, still_waiting, keyed, again, left = asyncio.run(main())
    assert [n for n in declared if n in TOOLS] == []
    assert status == UNAVAILABLE
    assert guest_heard == [] and still_waiting == QUEUED
    assert keyed == [("async", "improve_yourself", item) for item in QUEUED]
    assert again == [] and left == []


# (queued, what each of three keyed sessions hears, what is left waiting after each)
BAD_FIRST = [["bad", "good"], [["good"], [], []], [[], [], []]]
BAD_LAST = [["good", "bad"], [["good"], [], []], [["bad"], [], []]]


@pytest.mark.parametrize(
    ("order", "expected", "left"), [BAD_FIRST, BAD_LAST], ids=["first", "last"]
)
def test_an_announcement_say_now_refuses_is_dropped_not_kept(
    self_improve, tmp_path, order, expected, left
):
    from speakrail.plugins.result import MAX_RESULT_CHARS

    bad = {"job_id": "j9", "status": "failed", "say": "x" * MAX_RESULT_CHARS, "next": "n"}
    named = {"bad": bad, "good": QUEUED[0]}
    queue(self_improve, [named[k] for k in order])

    async def main():
        heard_by, after = [], []
        for name in ("keyed-1", "keyed-2", "keyed-3"):
            s = make_session(tmp_path, name, trusted=True)
            try:
                await start(s)
                heard_by.append(heard(s))
                after.append(waiting(self_improve))
            finally:
                await s.close()
        return heard_by, after

    heard_by, after = asyncio.run(main())
    # Oversized first: the session took the next item, so it is open and the oversized one is
    # dropped at once. Oversized last: it waits for one more keyed session, which drops it.
    # Either way it is not left waiting for every keyed session to come.
    assert heard_by == [[("async", "improve_yourself", named[k]) for k in s] for s in expected]
    assert after == [[named[k] for k in s] for s in left]


def test_tools_absent_without_the_key(self_improve, tmp_path):
    async def declared(trusted: bool) -> list[str]:
        s = make_session(tmp_path, f"s-{trusted}", trusted=trusted)
        try:
            return [d["function"]["name"] for d in s.decls if d["function"]["name"] in TOOLS]
        finally:
            await s.close()

    assert asyncio.run(declared(False)) == []
    assert asyncio.run(declared(True)) == TOOLS


def test_live_result_goes_to_keyed_sessions_only(self_improve, tmp_path):
    result = {"job_id": "j3", "status": "ready", "say": "a fix is ready", "next": "Ask."}

    async def main():
        guest = make_session(tmp_path, "guest-1", trusted=False)
        keyed = make_session(tmp_path, "keyed-1", trusted=True)
        try:
            await start(guest)
            await start(keyed)
            svc = sys.modules[f"{PACKAGE}.service"].current()
            count = await sys.modules[f"{PACKAGE}.announce"].deliver(svc, result, "phone")
            return count, heard(guest), heard(keyed), waiting(self_improve)
        finally:
            await guest.close()
            await keyed.close()

    count, guest, keyed, left = asyncio.run(main())
    assert count == 1
    assert guest == [] and keyed == [("async", "improve_yourself", result)]
    assert left == []

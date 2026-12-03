"""The shipped timers and system_check plugins inside core: a timer set from a real session's tool
call rings in that session with a notice on its page, shows in the drawer and is cancelled from
it, and nothing of it is left running at server stop. Nothing leaves the machine."""

import asyncio
import dataclasses
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import (
    async_results,
    cascade,
    # Imported before `load` patches config.CFG: a session imports it on first use and it binds
    # the CFG of that moment, so later tests in the process would read the patched settings.
    wake,  # noqa: F401
)
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


@pytest.fixture
def load(tmp_path, monkeypatch):
    """load(*names) activates a registry with the shipped plugins `names` switched on."""
    changed = dataclasses.replace(config.CFG, home=str(tmp_path / "home"))
    monkeypatch.setattr(config, "CFG", changed)
    monkeypatch.setattr(ms, "CFG", changed)
    monkeypatch.setattr(cascade.Session, "start", quiet)
    monkeypatch.setattr(async_results, "_subs", [])

    def go(*names):
        root = tmp_path / "plugins"
        for name in names:
            shutil.copytree(
                ROOT / "plugins" / name,
                root / name,
                ignore=shutil.ignore_patterns("tests", "__pycache__"),
            )
        tables = {name: {"enabled": True} for name in names}
        registry = plugins.load([root], tables, reserved_tools=set(), context=plugins.app_context)
        assert all(s.state == "on" for s in registry.statuses), registry.statuses
        plugins.activate(registry)
        return registry

    yield go
    plugins.activate(plugins.Registry())
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


def make_session(sent) -> ms.MicroSession:
    s = ms.MicroSession(
        cascade.Cfg(search="searxng"), Hub(), sent.append, mcfg=ms.MicroCfg(bias={})
    )
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    return s


def set_timer(seconds, label):
    return plugins.run_tool(
        "set_timer",
        {"seconds": seconds, "label": label},
        http=None,
        utterance="",
        state={},
        default_timeout_s=5,
    )


def test_a_timer_rings_in_the_session_with_a_notice_before_its_result(load):
    load("timers")
    sent = []

    async def scenario():
        await plugins.emit("server_start")
        s = make_session(sent)
        queued = []
        s._push = lambda items: queued.append((len(sent), items))
        await s.start()
        answer = await set_timer(1, "tea")
        await asyncio.sleep(1.3)
        await s.close()
        await plugins.emit("server_stop")
        return answer, queued

    answer, queued = asyncio.run(scenario())
    assert answer["set"] is True and answer["label"] == "tea"
    notices = [e for e in sent if e.get("type") == "notice"]
    assert notices == [{"type": "notice", "text": "⏰ tea timer"}]
    assert not [e for e in sent if e.get("type") == "timer"]  # the old message is gone
    (at, items), *_ = queued
    assert items == [
        (
            "async",
            "timer",
            {"timer": "tea", "done": True, "duration": "1 second", "say": "Your tea timer is done"},
        )
    ]
    assert sent.index(notices[0]) < at  # the page heard of it before the result was queued


def test_a_timer_fires_after_the_session_that_set_it_has_closed(load, capsys):
    load("timers")
    sent = []

    async def scenario():
        await plugins.emit("server_start")
        s = make_session(sent)
        await s.start()
        # as the session runs a plugin tool: with its own work, which ends when it closes
        answer = await plugins.run_tool(
            "set_timer",
            {"seconds": 1, "label": "tea"},
            http=None,
            utterance="",
            state={},
            default_timeout_s=5,
            work=s.plugin_work,
        )
        await s.close()
        await asyncio.sleep(1.3)
        await plugins.emit("server_stop")
        return answer

    assert asyncio.run(scenario())["set"] is True
    assert "[timers] fired 'tea' sessions=0 phone=False" in capsys.readouterr().out
    assert not [e for e in sent if e.get("type") == "notice"]  # the closed session heard nothing


def test_the_drawer_lists_and_cancels_a_timer_and_server_stop_leaves_none_running(load):
    load("timers")

    async def scenario():
        await plugins.emit("server_start")
        await set_timer(600, "pasta")
        await set_timer(60, "tea")
        listed = await plugins.panels()
        cancelled = await plugins.run_action("timers", "cancel", "pasta")
        after = await plugins.panels()
        await plugins.emit("server_stop")
        await asyncio.sleep(0)
        left = [t for t in asyncio.all_tasks() - {asyncio.current_task()} if not t.done()]
        return listed, cancelled, after, left

    listed, cancelled, after, left = asyncio.run(scenario())
    (panel,) = listed
    assert panel["title"] == "Timers"
    assert [(r["id"], r["actions"]) for r in panel["rows"]] == [
        ("tea", ["cancel"]),
        ("pasta", ["cancel"]),
    ]
    assert cancelled == {"cancelled": ["pasta"]}
    assert [r["id"] for r in after[0]["rows"]] == ["tea"]
    assert left == [], "a timer task outlived the server"


def test_before_server_start_set_timer_answers_the_fixed_error(load):
    load("timers")
    answer = asyncio.run(set_timer(60, "tea"))
    assert answer == {"error": "timers are not running yet; try again in a moment"}


def test_both_plugins_are_off_by_default_and_their_tools_leave_core():
    from speakrail.harness.core_tools import CORE_TOOL_NAMES
    from speakrail.harness.tools import LOCAL_TOOLS

    names = {"set_timer", "list_timers", "cancel_timer", "system_check"}
    assert not names & CORE_TOOL_NAMES and not names & set(LOCAL_TOOLS)
    for name in ("timers", "system_check"):
        manifest = (ROOT / "plugins" / name / "plugin.toml").read_text(encoding="utf-8")
        assert "enabled" not in manifest

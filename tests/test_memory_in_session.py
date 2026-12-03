"""The shipped memory plugin inside a real session: what it may touch under the home, and what
happens to the jobs it starts. Core's own session, the plugin as it is in the repository; the
model, ASR, TTS and the helper are fakes, and nothing leaves the machine."""

import asyncio
import builtins
import dataclasses
import io
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import cli, config, plugins
from speakrail.harness import cascade
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
OLD_FACT = "ZZ-old-home-fact: the cat is called Biscuit"
OLD_TAIL = "User: ZZ-old-home-tail"
OLD_NOTE = "- ZZ-old-home-note\n"
OLD_AUDIT = '{"ts": "2026-01-01T00:00:00+00:00", "source": "user", "add": ["ZZ-old-home-audit"]}\n'
PLUGIN_DATA = "plugin_data"

# A helper that is asked and never answers, and says when it was cancelled.
HELPER = """
import asyncio

from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


class Helper:
    async def ask(self, prompt, limit_s):
        LOG.append("asked")
        try:
            await asyncio.sleep(60)
        finally:
            LOG.append("ended")


@plugin.provides("helper")
def helper(ctx):
    return Helper()
"""
HELPER_MANIFEST = (
    'name = "fake_helper"\ndescription = "d"\nversion = "1"\ncontacts = []\nhosted_model = false\n'
    "secrets = []\npython_requires = []\n[config]\n"
)


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


def make_session() -> ms.MicroSession:
    s = ms.MicroSession(
        cascade.Cfg(search="searxng"), Hub(), lambda event: None, mcfg=ms.MicroCfg(bias={})
    )
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    return s


def reply() -> SimpleNamespace:
    return SimpleNamespace(turn=SimpleNamespace(id=1, text=lambda: " hi "), held=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty temp home that core and the plugins are pointed at."""
    path = tmp_path / "home"
    path.mkdir()
    changed = dataclasses.replace(
        config.CFG, home=str(path), plugin_data_dir=str(path / PLUGIN_DATA)
    )
    monkeypatch.setattr(config, "CFG", changed)
    monkeypatch.setattr(ms, "CFG", changed)
    monkeypatch.setattr(cascade.Session, "start", quiet)
    yield path
    plugins.activate(plugins.Registry())
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


@pytest.fixture
def load_memory(tmp_path):
    """load_memory(auto=False, helper=False) activates a registry with the shipped memory plugin
    switched on, and with a helper that never answers if asked for."""

    def go(*, auto: bool = False, helper: bool = False) -> plugins.Registry:
        root = tmp_path / "plugins"
        shutil.copytree(
            ROOT / "plugins" / "memory",
            root / "memory",
            ignore=shutil.ignore_patterns("tests", "__pycache__"),
        )
        tables: dict = {"memory": {"enabled": True, "auto": auto}}
        if helper:
            (root / "fake_helper").mkdir()
            (root / "fake_helper" / "plugin.toml").write_text(HELPER_MANIFEST, encoding="utf-8")
            (root / "fake_helper" / "plugin.py").write_text(HELPER, encoding="utf-8")
            tables["fake_helper"] = {"enabled": True}
        registry = plugins.load([root], tables, reserved_tools=set(), context=plugins.app_context)
        assert all(s.state == "on" for s in registry.statuses), registry.statuses
        plugins.activate(registry)
        return registry

    return go


def files_under(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def put_old_memory(home: Path) -> list[Path]:
    """The four files an owner has from before the plugin, where the old code kept them."""
    (home / "memory").mkdir()
    (home / "logs").mkdir()
    db = sqlite3.connect(home / "memory" / "nova.db")
    # The same tables the plugin's store makes, cut out of the text of its SCHEMA so they cannot
    # drift.
    folder = ROOT / "plugins" / "memory" / "store.py"
    schema = folder.read_text().split('SCHEMA = """', 1)[1].split('"""', 1)[0]
    db.executescript(schema)
    now = time.time()
    db.execute(
        "INSERT INTO facts(text, person, category, importance, created, updated, source, speaker)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (OLD_FACT, "household", "", 2, now, now, "user", ""),
    )
    db.commit()
    db.close()
    (home / "nova-memory.md").write_text(OLD_NOTE)
    (home / "logs" / "memory.jsonl").write_text(OLD_AUDIT)
    (home / "last_session.json").write_text(
        json.dumps({"ts": time.time() - 60, "lines": [OLD_TAIL]})
    )
    return [
        home / "memory" / "nova.db",
        home / "nova-memory.md",
        home / "logs" / "memory.jsonl",
        home / "last_session.json",
    ]


@pytest.fixture
def opened(monkeypatch):
    """opened() -> the paths the code under test has opened so far, by any of the ways."""
    seen: list[str] = []
    real_open, real_connect = builtins.open, sqlite3.connect

    def spy_open(file, *args, **kwargs):
        seen.append(str(file))
        return real_open(file, *args, **kwargs)

    def spy_connect(database, *args, **kwargs):
        seen.append(str(database))
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    monkeypatch.setattr(sqlite3, "connect", spy_connect)
    return lambda: list(seen)


def test_old_memory_files_in_the_home_are_neither_read_nor_changed(home, load_memory, opened):
    old = put_old_memory(home)
    before = files_under(home)
    already = len(opened())  # what the test read itself, above, is not the plugin's reading
    load_memory()

    async def scenario():
        s = make_session()
        await s.start()
        results = [
            await s._run_tool(reply(), "remember", {"fact": "Bin day is Tuesday"}),
            await s._run_tool(reply(), "recall", {"query": "bin"}),
            await s._run_tool(reply(), "recall", {"query": "Biscuit"}),
            await s._run_tool(reply(), "recall_conversations", {"query": "Biscuit"}),
            await s._run_tool(reply(), "forget", {"fact": "Bin day is Tuesday"}),
        ]
        prompt = s._system_text()
        s.hist = ["User: hello", "Assistant: hi"]
        await s.close()
        return results, prompt

    results, prompt = asyncio.run(scenario())
    during = opened()[already:]

    assert results[0]["saved"] and results[1]["count"] == 1
    assert results[2]["count"] == 0 and results[3]["count"] == 0  # the old fact is not found
    assert "ZZ-old-home" not in prompt and "ZZ-old-home" not in json.dumps(results)
    after = files_under(home)
    for path in old:
        key = str(path.relative_to(home))
        assert after[key] == before[key], f"{key} was changed"
    new = {key for key in after if key not in before}
    assert new and all(key.startswith(f"{PLUGIN_DATA}/memory/") for key in new), new
    assert not [p for p in during if p in {str(o) for o in old}], "an old file was opened"


def test_a_default_session_writes_nothing_under_the_home(home):
    # The memory table has settings and no `enabled = true`: the plugin stays off.
    registry = plugins.load(
        [ROOT / "plugins"],
        {"memory": {"auto": True}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    states = {s.name: s.state for s in registry.statuses}
    assert states["memory"] == "off" and set(states.values()) == {"off"}
    plugins.activate(registry)

    async def scenario():
        s = make_session()
        await s.start()
        s.hist = ["User: hello", "Assistant: hi", "User: more", "Assistant: yes"]
        s._system_text()
        await s.close()

    asyncio.run(scenario())

    assert list(home.rglob("*")) == []


def test_the_digest_and_the_extraction_outlive_the_session_and_end_at_server_stop(
    home, load_memory
):
    load_memory(auto=True, helper=True)
    log = lambda: sys.modules["nova_plugins.fake_helper"].LOG  # noqa: E731

    async def scenario():
        await plugins.emit("server_start")
        s = make_session()
        await s.start()
        s.hist = ["User: a", "Assistant: b", "User: c", "Assistant: d", "User: e"]
        await s.close()
        await asyncio.sleep(0.1)
        running = (list(log()), asyncio.all_tasks() - {asyncio.current_task()})
        await plugins.emit("server_stop")
        return running, list(log()), asyncio.all_tasks() - {asyncio.current_task()}

    (while_open, tasks_then), after, tasks_after = asyncio.run(scenario())

    assert while_open == ["asked", "asked"]  # the digest and the extraction, both still waiting
    assert tasks_then, "the jobs outlive the session's close"
    assert after == ["asked", "asked", "ended", "ended"]
    assert not [t for t in tasks_after if not t.done()], "a job is still running"


def test_plugin_list_names_what_the_memory_plugin_can_send_away(
    home, tmp_path, monkeypatch, capsys
):
    # `plugin list` prints the contacts and not the description, so the contacts must say it.
    root = tmp_path / "listed"
    shutil.copytree(
        ROOT / "plugins" / "memory",
        root / "memory",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    monkeypatch.setattr(config, "plugin_dirs", lambda: [root])
    monkeypatch.setattr(
        config, "plugin_settings", lambda: (None, {"memory": {"enabled": True}}, {})
    )

    assert cli.main(["plugin", "list"]) == 0

    row = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("memory"))
    assert "whatever fills the helper slot, when auto is on" in row
    assert "local" not in row

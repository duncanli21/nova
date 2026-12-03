"""The shipped self_improve plugin's drawer panel inside core (plan 3c-c M12): its buttons answer
only a page with the access key, as the old `/api/improve/*` routes did, and its rows reach
`/api/state`. Nothing leaves the machine and no job runs."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import config, plugins
from speakrail.harness import drawer

ROOT = Path(__file__).resolve().parent.parent
KEY = "test-key-123"


@pytest.fixture
def home(tmp_path, monkeypatch, cfg):
    """the shipped plugin on in a temp home, with one job ready to install, and the access key"""
    home, data = tmp_path / "home", tmp_path / "home" / "plugin_data"
    # `cfg`, not a patch of `config.CFG` alone: a module imported during the test would keep the
    # test's settings for the rest of the run.
    # No sessions saved: the plugin is not set up, whatever branch this checkout is on.
    cfg(home=str(home), plugin_data_dir=str(data), sessions_dir="")
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    root = tmp_path / "plugins"
    shutil.copytree(
        ROOT / "plugins" / "self_improve",
        root / "self_improve",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    tables = {"self_improve": {"enabled": True, "worktrees_dir": str(tmp_path / "wt")}}
    registry = plugins.load([root], tables, reserved_tools=set(), context=plugins.app_context)
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)
    issue = data / "self_improve" / "jobs" / "j1" / "issue.json"
    issue.parent.mkdir(parents=True)
    issue.write_text(json.dumps({"id": "j1", "status": "ready", "issue": "make it kinder"}))
    yield issue
    plugins.activate(plugins.Registry())


def call(method, path, body=None, key=KEY):
    async def go():
        app = web.Application()
        drawer.add_routes(app)
        async with TestClient(TestServer(app)) as c:
            r = await c.request(method, path + (f"?ck={key}" if key else ""), json=body)
            return r.status, await r.json()

    return asyncio.run(go())


@pytest.mark.parametrize("action", ["install", "decline", "cancel", "sync"])
def test_panel_actions_refuse_a_page_without_the_access_key(home, action):
    for key in ("", "nope"):
        status, answer = call("POST", f"/api/plugins/self_improve/{action}", {"id": "j1"}, key)
        assert (status, answer) == (401, {"error": "access key needed"})
    assert json.loads(home.read_text())["status"] == "ready"
    # jobs/j1/issue.json -> the plugin's data folder: no sync was prepared
    assert not (home.parents[2] / "sync").exists()


def test_the_panel_and_a_decline_reach_a_page_with_the_key(home):
    status, state = call("GET", "/api/state")
    assert status == 200
    assert state["panels"] == [
        {
            "plugin": "self_improve",
            "title": "Self-improve",
            "rows": [
                {
                    "id": "setup",
                    "text": "not set up",
                    "detail": "run: python -m speakrail plugin run self_improve setup",
                    "actions": [],
                },
                {
                    "id": "j1",
                    "text": "make it kinder",
                    "detail": "j1 · ready · 0 min old",
                    "actions": ["install", "decline"],
                },
            ],
            "actions": {
                "install": {
                    "label": "Install",
                    "confirm": f"Install this fix? {config.CFG.assistant_name} restarts when idle.",
                },
                "decline": {"label": "Decline", "confirm": ""},
                "cancel": {"label": "Cancel", "confirm": ""},
                "sync": {
                    "label": "Sync with main",
                    "confirm": f"Bring the latest main into {config.CFG.assistant_name}? "
                    f"{config.CFG.assistant_name} restarts when idle.",
                },
            },
        }
    ]
    status, answer = call("POST", "/api/plugins/self_improve/decline", {"id": "j1"})
    assert (status, answer["status"]) == (200, "declined")
    assert json.loads(home.read_text())["status"] == "declined"

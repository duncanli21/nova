"""the settings & insight drawer (harness/drawer.py, config.py's settings layer): auth on every endpoint, settings round trip and
layering, persona editor limits, jobs, restart (mocked), live apply. Offline, no engines."""
import asyncio
import json
import os
import re
import shlex
import subprocess
import time
import tomllib
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from speakrail import config
from speakrail.harness import drawer

KEY = "test-key-123"


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    """a private persona folder, settings file and self-improve folder; the access key set"""
    pd = tmp_path / "persona"; pd.mkdir()
    (pd / "nova.md").write_text("# header comment\n# second comment\nYou are Nova. Warm and short.\n")
    (pd / "nova-witty.md").write_text("You are Nova, witty.\n")
    cfg(persona_dir=str(pd), settings_file=str(tmp_path / "settings.json"), home=str(tmp_path / "home"), persona="nova", wake="", wake_on="")
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(drawer, "_tools", type(drawer._tools)(maxlen=30)); monkeypatch.setattr(drawer, "_turns", type(drawer._turns)(maxlen=10))
    return tmp_path


def call(method, path, body=None, key=KEY, headers=None, prefix=""):
    async def go():
        app = web.Application(); drawer.add_routes(app, prefix)
        async with TestClient(TestServer(app)) as c:
            sep = "&" if "?" in path else "?"
            r = await c.request(method, prefix + path + (f"{sep}ck={key}" if key else ""), json=body, headers=headers)
            try: data = await r.json()
            except Exception: data = None
            return r.status, data
    return asyncio.run(go())


ENDPOINTS = [("GET", "/api/state"), ("POST", "/api/settings"), ("GET", "/api/persona?name=nova"), ("PUT", "/api/persona"),
             ("POST", "/api/session/new"), ("POST", "/api/session/restart"),
             ("POST", "/api/plugins/demo/go"), ("POST", "/api/tasks/cancel"), ("GET", "/api/voices")]


@pytest.mark.parametrize("method,path", ENDPOINTS)
def test_every_endpoint_refuses_without_or_with_a_wrong_key(env, monkeypatch, method, path):
    boom = []
    monkeypatch.setattr(drawer, "restart", lambda *a, **k: boom.append("restart"))
    monkeypatch.setattr(drawer, "new_conversation", lambda: boom.append("new"))
    assert call(method, path, {"confirm": True, "name": "nova", "text": "x"}, key="")[0] == 401
    assert call(method, path, {"confirm": True}, key="nope")[0] == 401
    assert boom == []


def test_no_access_key_on_the_server_refuses_everything(env, monkeypatch):
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY")
    for method, path in ENDPOINTS: assert call(method, path, {}, key="anything")[0] == 401, path


def test_key_by_header_works_and_other_origins_are_refused(env):
    assert call("GET", "/api/state", key="", headers={"X-Nova-Key": KEY})[0] == 200
    assert call("GET", "/api/state", headers={"Origin": "http://evil.example"})[0] == 403


def test_live_prefix_routes_exist_too(env):
    assert call("GET", "/api/state", prefix="/live")[0] == 200
    assert call("GET", "/api/state", prefix="/live", key="")[0] == 401


def test_state_snapshot_shape_without_a_session(env):
    st, d = call("GET", "/api/state")
    assert st == 200 and d["session"] == {"active": False, "state": "no session"}
    assert {"turns", "tools", "handoffs", "gpu", "settings", "personas"} <= set(d)
    assert d["settings"]["persona"] == "nova" and "nova" in d["personas"]
    assert d["panels"] == []   # no plugin is enabled here


def test_a_drawer_cancel_answers_ok_already_done_or_no_such_task_and_never_an_exceptions_text(env):
    """Nova: POST /api/tasks/cancel {task_id} cancels one of the attached session's hand-offs through the task registry"""
    secret = "/home/someone/.keys/abc123"
    class Tasks:
        def __init__(self): self.asked = []
        def cancel(self, owner, task_id):
            self.asked.append((owner, task_id))
            if task_id == "c3": raise RuntimeError(secret)
            return {"c1": {"ok": True}, "c2": {"error": "already done"}}.get(task_id, {"error": "not found"})
    class Sess:
        handoff_runners = {"claude_code": object()}; task_registry = Tasks(); session_key = "live-x"
    assert call("POST", "/api/tasks/cancel", {"task_id": "c1"}) == (404, {"error": "no such task"})   # no live session
    s = Sess(); drawer.attach(s)
    answers = [call("POST", p, {"task_id": t}, prefix=pre) for p, t, pre in
               (("/api/tasks/cancel", "c1", ""), ("/api/tasks/cancel", "c2", "/live"), ("/api/tasks/cancel", "c9", ""), ("/api/tasks/cancel", "c3", ""))]
    assert answers[:3] == [(200, {"ok": True}), (200, {"error": "already done"}), (404, {"error": "no such task"})]
    assert answers[3] == (500, {"error": "RuntimeError"}) and secret not in json.dumps(answers)
    assert [call("POST", "/api/tasks/cancel", b)[0] for b in ({}, {"task_id": 5}, {"task_id": ""})] == [400, 400, 400]
    assert s.task_registry.asked == [("live-x", "c1"), ("live-x", "c2"), ("live-x", "c9"), ("live-x", "c3")]


def test_the_old_reminders_route_is_gone(env):
    for prefix in ("", "/live"):
        status, _ = call("POST", "/api/reminders/delete", {"id": "a"}, prefix=prefix)
        assert status == 404


def test_state_never_contains_env_values_or_secrets(env, monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_API_TOKEN", "tok-very-secret-value")
    monkeypatch.setenv("HA_TOKEN", "ha-very-secret-value")
    drawer.observe({"type": "tool", "name": "x", "args": {"api_key": "sk-zzz", "lat": 1.5, "q": "hello"}, "result": {"token": "abc", "n": 1}, "ms": 3})
    text = json.dumps(call("GET", "/api/state")[1])
    for bad in ("tok-very-secret-value", "ha-very-secret-value", KEY, "sk-zzz", "abc\""): assert bad not in text
    assert '"hello"' in text or "hello" in text and "[hidden]" in text


# ---------------------------------------------------------------- settings
def test_settings_round_trip_applies_live_and_persists(env):
    st, d = call("POST", "/api/settings", {"duck_gain": 0.3, "echo_window_s": 0, "ui_volume": 0.5, "ui_chime_volume": 0.25})
    assert st == 200 and d["duck_gain"] == 0.3 and d["echo_window_s"] == 0
    assert config.CFG.duck_gain == 0.3 and config.CFG.echo_window_s == 0.0         # live: the running CFG changed
    saved = json.load(open(config.settings_path(config.CFG)))
    assert saved == {"duck_gain": 0.3, "echo_window_s": 0.0, "ui_chime_volume": 0.25, "ui_volume": 0.5}
    assert call("GET", "/api/state")[1]["settings"]["duck_gain"] == 0.3
    assert not [f for f in os.listdir(os.path.dirname(config.settings_path(config.CFG))) if f.endswith(".tmp")]    # written atomically


@pytest.mark.parametrize("body", [{"duck_gain": 2}, {"duck_gain": "x"}, {"echo_window_s": -1}, {"ui_mic_mute": True}, {"ui_volume": True},
                                  {"nope": 1}, {"srctl": "/bin/rm"}, {"restart_cmd": "id"}, {"persona": "../etc/passwd"}, {"persona": "missing"}, {}, {"wake_on": "maybe"}])
def test_bad_settings_are_refused_and_change_nothing(env, body):
    before = config.settings_path(config.CFG).exists()
    st, d = call("POST", "/api/settings", body)
    assert st == 400 and "error" in d and config.settings_path(config.CFG).exists() == before


def test_a_bad_value_among_good_ones_changes_nothing(env):
    assert call("POST", "/api/settings", {"duck_gain": 0.1, "ui_volume": 9})[0] == 400
    assert config.CFG.duck_gain != 0.1 and not config.settings_path(config.CFG).exists()


def test_saved_settings_layer_over_the_environment_on_load(env, tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"duck_gain": 0.2, "persona": "nova-witty", "ui_mic_mute": True, "restart_cmd": "evil", "echo_window_s": 99}))
    c = config.load({"SPEAKRAIL_DUCK_GAIN": "0.9", "SPEAKRAIL_ECHO_WINDOW_S": "5", "SPEAKRAIL_SETTINGS": str(p), "PERSONA": "nova"})
    assert (c.duck_gain, c.persona) == (0.2, "nova-witty") and not hasattr(c, "ui_mic_mute")      # the file wins over env
    assert c.echo_window_s == 5.0 and c.restart_cmd == ""                            # out of range / not a drawer setting: ignored
    assert config.load({"SPEAKRAIL_SETTINGS": str(tmp_path / "missing.json")}).duck_gain == config.Config().duck_gain
    p.write_text("{ not json"); assert config.load({"SPEAKRAIL_SETTINGS": str(p)}).persona == "nova"       # a broken file never stops Nova starting


def test_settings_file_defaults_to_home(env):
    assert str(config.settings_path(config.Config(home="/x/y"))) == "/x/y/settings.json"
    assert config.settings_path(config.Config(home="/x/y", settings_file="/z/s.json")).as_posix() == "/z/s.json"


def test_duck_gain_and_wake_reach_the_running_session(env):
    from speakrail.harness.session import MicroCfg

    class Gate:
        awake = False; name = "nova"
        def close(self): self.closed = True
        def start(self): self.started = True

    class Sess:
        m = MicroCfg(); wake = None
        sent = []
        def send(self, o): self.sent.append(o)
    s = Sess(); drawer.attach(s)
    call("POST", "/api/settings", {"duck_gain": 0.2})
    assert s.m.duck_gain == 0.2
    import speakrail.harness.wake as W
    g = Gate()
    orig = W.WakeGate
    W.WakeGate = lambda sess: g
    try:
        call("POST", "/api/settings", {"wake_on": True}); assert s.wake is g and g.started and drawer.settings_view()["wake_on"] is True
        call("POST", "/api/settings", {"wake_on": False}); assert s.wake is None and g.closed and drawer.settings_view()["wake_on"] is False
    finally: W.WakeGate = orig


def test_turning_wake_on_again_leaves_the_running_gate_alone(env, monkeypatch):
    from speakrail.harness.session import MicroCfg

    class Gate:
        awake = False; name = "nova"; started = closed = 0
        def close(self): self.closed += 1
        def start(self): self.started += 1

    class Sess:
        m = MicroCfg(); sent = []
        def send(self, o): self.sent.append(o)

    running, spare = Gate(), Gate()
    s = Sess(); s.wake = running; running.started = 1
    drawer.attach(s)
    import speakrail.harness.wake as W
    monkeypatch.setattr(W, "WakeGate", lambda sess: spare)
    call("POST", "/api/settings", {"wake_on": True})
    assert s.wake is running and (running.started, running.closed) == (1, 0)
    assert (spare.started, spare.closed) == (0, 0)      # the one built to compare is just dropped


def test_wake_on_overrides_the_environment_names(cfg, monkeypatch):
    from speakrail.harness import wake
    sess = type("S", (), {"send": lambda self, o: None, "_line": lambda self, t: None})()
    for kw, want in [({"wake": "nova"}, True), ({"wake": "nova", "wake_on": "off"}, False), ({"wake": "", "wake_on": "on"}, True),
                     ({"wake": ""}, False), ({"wake": "ada", "wake_on": "on"}, True), ({"wake": "", "wake_on": "off"}, False)]:
        # wake may have been first imported while another test had CFG patched, so point its CFG at this case explicitly
        monkeypatch.setattr(wake, "CFG", cfg(**{"wake_on": "", **kw}))
        gate = wake.make_gate(sess)
        assert (gate is not None) is want, kw
        if gate is not None and kw["wake"] == "": assert gate.name == "nova"        # on without a configured name falls back to nova


# ---------------------------------------------------------------- persona
def test_persona_read_and_write_keep_comments(env):
    st, d = call("GET", "/api/persona?name=nova")
    assert st == 200 and d["text"] == "You are Nova. Warm and short." and d["comments"] == ["# header comment", "# second comment"]
    st, d = call("PUT", "/api/persona", {"name": "nova", "text": "You are Nova.\nVery calm."})
    assert st == 200
    raw = open(os.path.join(config.CFG.persona_dir, "nova.md")).read()
    assert raw == "# header comment\n# second comment\n\nYou are Nova.\nVery calm.\n"
    from speakrail.harness import persona
    assert persona.manner("nova") == "You are Nova. Very calm."         # what the next conversation reads
    assert os.listdir(config.CFG.persona_dir).count("nova.md.tmp") == 0


@pytest.mark.parametrize("name", ["../x", "..", "nova/../../etc/passwd", "/etc/passwd", "nova.md", "nova\x00", "", "unknown", "NOVA", None, 5])
def test_persona_path_traversal_and_unknown_names_are_refused(env, tmp_path, name):
    assert call("PUT", "/api/persona", {"name": name, "text": "pwned"})[0] == 400
    assert call("GET", "/api/persona?name=" + str(name or ""))[0] == 400
    assert not (tmp_path / "x.md").exists() and not list(tmp_path.glob("*.md"))
    assert "pwned" not in "".join(open(os.path.join(config.CFG.persona_dir, f)).read() for f in os.listdir(config.CFG.persona_dir))


def test_persona_symlink_is_refused(env, tmp_path):
    victim = tmp_path / "victim.md"; victim.write_text("original")
    link = os.path.join(config.CFG.persona_dir, "nova-witty.md"); os.remove(link); os.symlink(victim, link)
    assert call("PUT", "/api/persona", {"name": "nova-witty", "text": "pwned"})[0] == 400
    assert victim.read_text() == "original" and call("GET", "/api/persona?name=nova-witty")[0] == 400


def test_persona_dir_itself_a_symlink_still_stays_inside(env, tmp_path):
    real = tmp_path / "real"; real.mkdir(); (real / "nova.md").write_text("You are Nova.\n")
    link = tmp_path / "plink"; os.symlink(real, link)
    config.apply_settings(config.CFG, {}) ; object.__setattr__(config.CFG, "persona_dir", str(link))
    assert call("PUT", "/api/persona", {"name": "nova", "text": "Edited text."})[0] == 200        # the folder is a symlink the operator chose
    assert (real / "nova.md").read_text().endswith("Edited text.\n")


@pytest.mark.parametrize("text", ["", "   \n", "# only a comment", "fine\n# sneaky comment line", "x" * 4001, None, 7])
def test_persona_bad_text_is_refused(env, text):
    before = open(os.path.join(config.CFG.persona_dir, "nova.md")).read()
    assert call("PUT", "/api/persona", {"name": "nova", "text": text})[0] == 400
    assert open(os.path.join(config.CFG.persona_dir, "nova.md")).read() == before


def test_builtin_persona_without_a_file_can_be_read_and_created(env):
    os.remove(os.path.join(config.CFG.persona_dir, "nova.md"))
    d = call("GET", "/api/persona?name=nova")[1]
    assert d["from_file"] is False and d["text"].startswith("You are {name}")
    assert call("PUT", "/api/persona", {"name": "nova", "text": "A new Nova."})[0] == 200
    assert open(os.path.join(config.CFG.persona_dir, "nova.md")).read() == "A new Nova.\n"


def test_persona_pick_is_saved_and_used_by_the_next_conversation(env):
    assert call("POST", "/api/settings", {"persona": "nova-witty"})[0] == 200
    assert config.CFG.persona == "nova-witty" and json.load(open(config.settings_path(config.CFG)))["persona"] == "nova-witty"
    from speakrail.harness.session import MicroCfg

    class Sess:
        m = MicroCfg(persona="nova"); R = None; reset_due = None; did = []
        def _do_reset(self): self.did.append((self.m.persona, self.reset_due))
        def _cancel_reply(self, why): self.did.append(why)
    s = Sess(); drawer.attach(s)
    assert call("POST", "/api/session/new")[1] == {"ok": True, "persona": "nova-witty"}
    assert s.did == [("nova-witty", "")]


def test_new_conversation_cancels_a_reply_and_needs_a_session(env):
    assert call("POST", "/api/session/new")[1] == {"error": "no live session"}

    class Sess:
        R = object(); reset_due = None; did = []; m = None
        def _do_reset(self): self.did.append("reset")
        def _cancel_reply(self, why): self.did.append(why)
    s = Sess(); drawer.attach(s)
    assert call("POST", "/api/session/new")[0] == 200 and s.did == ["new conversation", "reset"]


# ---------------------------------------------------------------- jobs
def test_drawer_has_no_improve_routes_or_section(env):
    """self-improvement is the self_improve plugin's panel (plan 3c-c M12), as the timers are the timers plugin's: core
    has no section, route or store of either"""
    import re
    from pathlib import Path
    for path in ("/api/improve/install", "/api/improve/cancel", "/api/timers/cancel"):
        assert call("POST", path, {"job_id": "j1"})[0] == 404, path
    assert "jobs" not in call("GET", "/api/state")[1]
    live = Path(drawer.__file__).parent / "web" / "live"
    page = (live / "index.html").read_text() + (live / "drawer.js").read_text()
    assert not re.search(r"improve|dImprove|dSecJobs|renderJobs", page)
    assert not re.search(r"self_improve|_jobs\b|_improve\b", Path(drawer.__file__).read_text())


# ---------------------------------------------------------------- plugin panels and actions
LIMIT = 0.2    # the time limits these tests give panels and actions
MARGIN = 0.3   # what /api/state may take beyond a limit


@pytest.fixture
def demo(env, cfg):
    """demo(plugin) makes it the one enabled plugin, named `demo`"""
    from pathlib import Path

    from speakrail import plugins

    cfg(plugin_panel_timeout_s=LIMIT, plugin_tool_timeout_s=LIMIT)

    def enable(plugin):
        manifest = plugins.Manifest("demo", "d", "1", (), False, (), (), {}, Path("demo"))
        registry = plugins.Registry()
        registry.add(plugins.Loaded(manifest, plugin, {}))
        plugins.activate(registry)

    yield enable
    plugins.activate(plugins.Registry())


def acting(body):
    from speakrail.plugin_api import Plugin
    plugin = Plugin()
    plugin.action("go", label="Go")(body)
    return plugin


async def _go(ctx, row_id): return {"went": row_id}


def test_the_state_route_has_the_panels_of_the_enabled_plugins(demo):
    assert call("GET", "/api/state")[1]["panels"] == []
    plugin = acting(_go)
    plugin.panel("Things")(lambda ctx: [{"id": "a", "text": "one", "actions": ["go"]}])
    demo(plugin)
    for prefix in ("", "/live"):
        assert call("GET", "/api/state", prefix=prefix)[1]["panels"] == [
            {"plugin": "demo", "title": "Things", "actions": {"go": {"label": "Go", "confirm": ""}},
             "rows": [{"id": "a", "text": "one", "detail": "", "actions": ["go"]}]}]


def test_a_panel_that_swallows_cancellation_does_not_delay_the_state_past_the_limit(demo):
    from speakrail.plugin_api import Plugin
    plugin = Plugin()

    async def stubborn(ctx):
        try: await asyncio.sleep(30)
        except asyncio.CancelledError: await asyncio.sleep(1.0)

    async def fine(ctx): return []
    plugin.panel("Stubborn")(stubborn); plugin.panel("Fine")(fine)
    demo(plugin)
    began = time.monotonic()
    st, d = call("GET", "/api/state")
    assert st == 200 and time.monotonic() - began < LIMIT + MARGIN
    assert [p["title"] for p in d["panels"]] == ["Fine"]


class ExplodingList(list):
    def __iter__(self):
        raise RuntimeError("SECRET-ITER token=abc")


class ExplodingRow(dict):
    def get(self, *args):
        raise RuntimeError("SECRET-GET token=abc")


def _state_with(demo, answer, caplog):
    from speakrail.plugin_api import Plugin
    plugin = Plugin()
    plugin.panel("Junk")(lambda ctx: answer)
    plugin.panel("Fine")(lambda ctx: [{"id": "g", "text": "fine"}])
    demo(plugin)
    with caplog.at_level("WARNING"):
        return call("GET", "/api/state")


@pytest.mark.parametrize("answer", [ExplodingList([{"id": "a", "text": "x"}]),
                                    [{"id": "a", "text": "x", "actions": ["x" * 40000]}]],
                         ids=["list-iter-raises", "over-the-size-limit"])
def test_a_panel_answer_that_cannot_be_checked_leaves_only_that_panel_out_of_a_200(demo, caplog, answer):
    st, d = _state_with(demo, answer, caplog)
    assert st == 200 and d["session"] and "handoffs" in d
    assert [p["title"] for p in d["panels"]] == ["Fine"]
    logged = "\n".join(r.getMessage() + (str(r.exc_info[1]) if r.exc_info else "") for r in caplog.records)
    assert "SECRET" not in logged and "abc" not in logged
    assert any("demo" in r.getMessage() for r in caplog.records)


def test_a_row_whose_get_raises_does_not_break_the_state(demo, caplog):
    st, d = _state_with(demo, [ExplodingRow({"id": "a", "text": "x"})], caplog)
    assert st == 200 and [p["title"] for p in d["panels"]] == ["Fine"]
    assert "SECRET" not in "\n".join(r.getMessage() for r in caplog.records)


def test_a_sync_panel_that_blocks_does_not_delay_the_state_past_the_limit(demo):
    from speakrail.plugin_api import Plugin
    plugin = Plugin()

    def sleepy(ctx):
        time.sleep(1.0)
        return [{"id": "a", "text": "late"}]

    plugin.panel("Sleepy")(sleepy)
    plugin.panel("Fine")(lambda ctx: [])
    demo(plugin)
    took = []

    async def go():
        app = web.Application(); drawer.add_routes(app)
        async with TestClient(TestServer(app)) as c:
            began = time.monotonic()
            r = await c.get(f"/api/state?ck={KEY}")
            took.append(time.monotonic() - began)   # closing the loop waits for the thread: not timed
            return r.status, await r.json()
    st, d = asyncio.run(go())
    assert st == 200 and took[0] < LIMIT + MARGIN
    assert [p["title"] for p in d["panels"]] == ["Fine"]


def test_an_action_runs_with_the_row_id_and_its_result_is_the_answer(demo):
    demo(acting(_go))
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}) == (200, {"went": "r1"})
    assert call("POST", "/api/plugins/demo/go?x=1", {"id": "r2"}, prefix="/live") == (200, {"went": "r2"})


def test_an_unknown_plugin_or_action_is_a_404_with_a_fixed_message(demo):
    demo(acting(_go))
    assert call("POST", "/api/plugins/demo/stop", {"id": "r1"}) == (404, {"error": "no such action"})
    assert call("POST", "/api/plugins/nobody/go", {"id": "r1"}) == (404, {"error": "no such action"})


@pytest.mark.parametrize("body", [{}, {"id": ""}, {"id": 5}, {"id": True}, {"id": None}, {"id": ["a"]}, [], "x"])
def test_an_id_that_is_not_non_empty_text_is_a_400_and_runs_nothing(demo, body):
    ran = []

    async def go(ctx, row_id): ran.append(row_id); return {}
    demo(acting(go))
    st, d = call("POST", "/api/plugins/demo/go", body)
    assert st == 400 and "error" in d and ran == []


def test_an_action_that_raises_answers_the_fixed_failure_never_its_text(demo):
    async def go(ctx, row_id): raise RuntimeError("secret path /home/x key=abc123")
    demo(acting(go))
    st, d = call("POST", "/api/plugins/demo/go", {"id": "r1"})
    assert st == 500 and d == {"error": "failed"}


def test_an_action_on_an_id_longer_than_a_panel_sends_is_a_400_and_never_runs(demo):
    from speakrail.plugins.panels import PANEL_ID_MAX
    pressed = []
    async def go(ctx, row_id): pressed.append(row_id); return {}
    demo(acting(go))
    assert call("POST", "/api/plugins/demo/go", {"id": "x" * (PANEL_ID_MAX + 1)})[0] == 400
    assert call("POST", "/api/plugins/demo/go", {"id": "x" * PANEL_ID_MAX})[0] == 200
    assert pressed == ["x" * PANEL_ID_MAX]


@pytest.mark.parametrize("own", [{"error": "failed"}, {"error": "timed out"},
                                 {"error": "could not reach the service"}])
def test_an_action_answering_in_the_runtimes_words_is_still_its_own_200(demo, own):
    async def go(ctx, row_id): return dict(own)
    demo(acting(go))
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}) == (200, own)


def test_a_late_action_is_a_504_and_a_malformed_one_a_500(demo):
    async def late(ctx, row_id): await asyncio.sleep(30)
    demo(acting(late))
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}) == (504, {"error": "timed out"})

    async def bad(ctx, row_id): return {"x": {1, 2}}
    demo(acting(bad))
    st, d = call("POST", "/api/plugins/demo/go", {"id": "r1"})
    assert st == 500 and "set" not in json.dumps(d) and d["error"]


def test_an_action_that_cannot_reach_its_service_is_a_502(demo):
    async def go(ctx, row_id): raise OSError("connect to 10.0.0.9 failed")
    demo(acting(go))
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}) == (502, {"error": "could not reach the service"})


def test_an_action_that_is_still_busy_from_before_is_a_503(demo):
    async def stubborn(ctx, row_id):
        try: await asyncio.sleep(30)
        except asyncio.CancelledError: await asyncio.sleep(1.0)

    async def go():
        app = web.Application(); drawer.add_routes(app)
        async with TestClient(TestServer(app)) as c:
            async def post():
                r = await c.post(f"/api/plugins/demo/go?ck={KEY}", json={"id": "r1"})
                return r.status, await r.json()
            return await post(), await post()
    demo(acting(stubborn))
    assert asyncio.run(go()) == ((504, {"error": "timed out"}), (503, {"error": "still busy with an earlier call; try again later"}))


def test_the_plugin_action_route_checks_origin_and_key_before_anything_runs(demo):
    ran = []

    async def go(ctx, row_id): ran.append(row_id); return {}
    demo(acting(go))
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}, key="")[0] == 401
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}, key="nope")[0] == 401
    assert call("POST", "/api/plugins/demo/go", {"id": "r1"}, headers={"Origin": "http://evil.example"})[0] == 403
    assert ran == []


# ---------------------------------------------------------------- restart
def test_restart_needs_confirm_and_runs_the_mocked_command_detached(env, monkeypatch, cfg):
    srctl = env / "scripts" / "srctl.sh"
    srctl.parent.mkdir(); srctl.write_text("#!/bin/sh\n")
    cfg(srctl=str(srctl))
    spawned = []
    monkeypatch.setattr(drawer.subprocess, "Popen", lambda argv, **kw: spawned.append((argv, kw)))
    assert call("POST", "/api/session/restart", {})[0] == 400 and call("POST", "/api/session/restart", {"confirm": "yes"})[0] == 400
    assert spawned == []
    st, d = call("POST", "/api/session/restart", {"confirm": True})
    assert st == 200 and d == {"restarting": True} and len(spawned) == 1
    argv, kw = spawned[0]
    assert argv[:3] == ["setsid", "nohup", "bash"] and kw["start_new_session"] is True and "srctl" in argv[-1] and "down" in argv[-1] and "up" in argv[-1]
    assert os.path.isdir(os.path.join(config.CFG.home, "logs"))


def test_restart_defaults_to_the_shipped_novactl(env, monkeypatch, cfg):
    cfg(srctl="", restart_cmd="")
    assert os.path.isfile(drawer.novactl()), "this checkout ships scripts/amd/novactl.sh"
    line = drawer.restart_argv()[-1]
    assert line.endswith("novactl.sh' restart") or line.endswith("novactl.sh restart")
    assert drawer.restart_status() == {"available": True, "why": ""}
    cfg(srctl=str(env / "no-such-srctl.sh"))                       # a configured script that is not there is not used
    assert drawer.restart_argv()[-1] == line


def test_restart_is_refused_with_a_reason_when_no_command_is_known(env, monkeypatch, cfg):
    cfg(srctl="", restart_cmd="")
    monkeypatch.setattr(drawer, "novactl", lambda: "")
    spawned = []
    monkeypatch.setattr(drawer.subprocess, "Popen", lambda argv, **kw: spawned.append(argv))
    st, d = call("POST", "/api/session/restart", {"confirm": True})
    assert st == 501 and "restart_cmd" in d["error"] and spawned == []
    st, state = call("GET", "/api/state")
    assert st == 200 and state["restart"]["available"] is False and "restart_cmd" in state["restart"]["why"]
    cfg(restart_cmd="echo restart-me")
    assert call("GET", "/api/state")[1]["restart"] == {"available": True, "why": ""}


def test_default_persona_and_voice_folders_are_under_the_home(env, cfg):
    cfg(persona_dir="", breeze_voices_dir="", models_dir="", home=str(env / "h"))
    assert config.persona_folder() == env / "h" / "personas"
    assert config.breeze_voices_folder() == env / "h" / "models" / "breeze-cpp" / "voices"
    cfg(models_dir=str(env / "m"))
    assert config.breeze_voices_folder() == env / "m" / "breeze-cpp" / "voices"
    cfg(persona_dir=str(env / "p"), breeze_voices_dir=str(env / "v"))
    assert config.persona_folder() == env / "p" and config.breeze_voices_folder() == env / "v"


def test_restart_command_is_configurable(env, monkeypatch, cfg):
    cfg(restart_cmd="echo restart-me")
    assert drawer.restart_argv() == ["setsid", "nohup", "bash", "-c", "echo restart-me"]
    assert config.load({"SPEAKRAIL_RESTART_CMD": "x y"}).restart_cmd == "x y"


def test_restart_under_the_service_runs_in_a_scope_of_its_own(env, monkeypatch, cfg):
    """Nova: stopping nova.service ends its whole cgroup, so the restart, which stops it first, starts outside it"""
    cfg(restart_cmd="echo restart-me", service_unit="nova.service")
    argv = drawer.restart_argv()
    assert argv[:3] + argv[4:] == ["systemd-run", "--user", "--collect", "--scope", "setsid", "nohup", "bash", "-c", "echo restart-me"]
    # a name of its own per restart: one whose `up` is still waiting would block a fixed one
    assert re.fullmatch(r"--unit=nova-restart-\d{10}", argv[3])


# What the restart is given of Nova's environment, copied here so a dropped name fails: srctl.sh's own needs and where Nova's home
# and settings are
RESTART_NEEDS = ("PATH", "HOME", "SRCTL_SET", "VRAM_MAX_USED_GB", "NOVA_HOME", "SPEAKRAIL_HOME", "NOVA_CONFIG", "SPEAKRAIL_CONFIG",
                 "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
SHELL_OWN = {"PWD", "SHLVL", "_"}                                   # what bash sets in every environment it runs a command in


def test_the_restart_child_gets_the_scrubbed_environment_cut_to_what_the_restart_needs(env, monkeypatch, cfg, tmp_path):
    """a fake restart command (the restart is never run here) writes the environment it got; every secret, NOVA_PLUGIN_* setting,
    moved variable and any other variable of Nova's stays out, and each name the restart needs comes through as it was"""
    shipped = Path(__file__).resolve().parents[2] / "plugins"
    manifest_secrets = sorted({s for f in shipped.glob("*/plugin.toml") for s in tomllib.loads(f.read_text())["secrets"]})
    assert manifest_secrets
    left_out = [*config.CORE_SECRETS, *manifest_secrets, "NOVA_PLUGIN_DEMO_TOKEN", "HA_URL", "NOVA_TEST_UNNAMED"]
    for name in left_out:
        monkeypatch.setenv(name, "marker")
    (tmp_path / "nova.toml").write_text("")
    given = {"SRCTL_SET": "SPEAKRAIL_WAKE=", "VRAM_MAX_USED_GB": "3.0", "NOVA_HOME": str(tmp_path / "home"),
             "SPEAKRAIL_HOME": str(tmp_path / "home"), "NOVA_CONFIG": str(tmp_path / "nova.toml"), "SPEAKRAIL_CONFIG": "",
             "XDG_RUNTIME_DIR": str(tmp_path / "run"), "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus"}
    for name, value in given.items():
        monkeypatch.setenv(name, value)
    out = tmp_path / "restart-env"
    cfg(restart_cmd=f"env -0 > {shlex.quote(str(out))}.part && mv {shlex.quote(str(out))}.part {shlex.quote(str(out))}")
    started = []

    def spawn(argv, **kw):
        started.append(subprocess.Popen(argv, **kw))
        return started[-1]

    assert drawer.restart(spawn) == {"restarting": True}
    started[0].wait(timeout=10)
    t0 = time.monotonic()
    while not out.exists() and time.monotonic() - t0 < 10: time.sleep(0.02)
    got = dict(x.split("=", 1) for x in out.read_text().split("\0") if x)
    assert [name for name in left_out if name in got] == []           # names only: a failure shows no value
    assert set(got) <= {*RESTART_NEEDS, *SHELL_OWN}
    assert {k: got.get(k) for k in RESTART_NEEDS} == {k: os.environ[k] for k in RESTART_NEEDS}


def test_restart_during_a_conversation_asks_twice(env, monkeypatch):
    spawned = []
    monkeypatch.setattr(drawer.subprocess, "Popen", lambda argv, **kw: spawned.append(argv))

    class Sess:
        wake = None; m = None
        def live_status(self): return {"in_user_turn": False, "replying": True, "speaking": True, "ctx_pct": 12.5, "awake": None}
    drawer.attach(Sess())
    st, d = call("POST", "/api/session/restart", {"confirm": True})
    assert st == 409 and d["busy"] is True and spawned == []
    assert call("POST", "/api/session/restart", {"confirm": True, "force": True})[0] == 200 and len(spawned) == 1


# ---------------------------------------------------------------- insight
def test_state_of_a_live_session_and_events(env, monkeypatch):
    class Reg:
        model = None

    class Tasks:                                                     # the task registry's running rows, every owner's
        def running(self):
            return [{"owner": "live-x", "task_id": "c1", "kind": "claude_code", "detail": "haiku", "age_s": 42.4},
                    {"owner": "live-y", "task_id": "c1", "kind": "claude_code", "detail": "opus", "age_s": 7.0}]
        def status(self, owner):                                     # Nova: its own list, where the expired ones are
            assert owner == "live-x"
            return {"tasks": [{"task_id": "c1", "kind": "claude_code", "status": "running", "elapsed_s": 42},
                              {"task_id": "c2", "kind": "claude_code", "status": "expired", "elapsed_s": 61.5}]}
        def interrupted(self, owner):                                # Nova: what a restart stopped, that it was told of
            assert owner == "live-x"
            return [{"task_id": "c0", "kind": "claude_code", "age_s": 30}]

    class Sess:
        wake = object(); handoff_runners = {"claude_code": Reg()}; m = None; task_registry = Tasks(); session_key = "live-x"
        def live_status(self): return {"in_user_turn": False, "replying": False, "speaking": False, "ctx_pct": 41.2, "ctx_tokens": 4120, "ctx_limit": 10000, "awake": False, "wake_name": "nova"}
    drawer.attach(Sess())
    sent = []
    send = drawer.tap(sent.append)
    for i in range(14): send({"type": "turn", "turn": i, "word_end_to_ear": 400 + i})
    for i in range(40): send({"type": "tool", "turn": 1, "name": "calculator", "args": {"expression": f"{i}+1"}, "result": {"value": i + 1}, "ms": 2})
    send({"type": "tool", "turn": 1, "name": "dice_roll", "args": {"expr": "x" * 500}, "result": {"error": "no dice"}, "ms": 900})
    send(None); send(b"\x00\x01")                                                                # audio and the end marker pass untouched
    assert len(sent) == 14 + 41 + 2
    d = call("GET", "/api/state")[1]
    assert d["session"]["state"] == "asleep" and d["session"]["ctx_pct"] == 41.2
    assert [t["ms"] for t in d["turns"]] == list(range(413, 403, -1))                           # last 10, newest first
    assert len(d["tools"]) == 30 and d["tools"][0]["name"] == "dice_roll" and d["tools"][0]["ok"] is False and len(d["tools"][0]["args"]) <= 140
    assert d["tools"][1]["args"] == '{"expression": "39+1"}' and d["tools"][1]["result"] == '{"value": 40}'
    assert d["handoffs"] == [{"task_id": "c1", "kind": "claude_code", "model": "haiku", "age_s": d["handoffs"][0]["age_s"], "status": "running"},
                             {"task_id": "c2", "kind": "claude_code", "model": "", "age_s": 62, "status": "expired"},
                             {"task_id": "c0", "kind": "claude_code", "model": "", "age_s": 30, "status": "interrupted"}] and d["handoffs"][0]["age_s"] >= 42


OPEN = "hermes chat --resume {session}"
SID = "20261125_140500_ab12cd"


def open_rows(trusted):
    """Nova: the drawer's hand-off rows of a session (keyed or not) whose agent tells where a job's session opens and
    whose frontier does not: c1 tracked, c2 hidden (no session), c3 a session id that fails SESSION_REF, f1 a question"""
    from types import SimpleNamespace
    from speakrail.plugin_api.slots import ReadAgent, ReadFrontier

    async def nothing(job): return {}
    agent = ReadAgent("claude_code", {}, "", 60, nothing, lambda key: None, open_command=OPEN)
    rows = {"c1": SID, "c2": None, "c3": "a b; rm", "f1": SID}

    class Tasks:
        def running(self):
            return [{"owner": "live-x", "task_id": t, "kind": "ask_frontier" if t[0] == "f" else "claude_code",
                     "detail": "haiku", "age_s": 4.0, "session": s} for t, s in rows.items()]
        def status(self, owner):
            return {"tasks": [{"task_id": "c4", "kind": "claude_code", "status": "expired", "elapsed_s": 9, "session": SID}]}
        def interrupted(self, owner):
            return [{"task_id": "c0", "kind": "claude_code", "age_s": 30, "session": SID}]

    class Sess:
        wake = None; session_key = "live-x"; task_registry = Tasks(); m = SimpleNamespace(trusted=trusted)
        handoff_runners = {"claude_code": agent, "ask_frontier": ReadFrontier(60, nothing)}
        def live_status(self): return {}
    drawer.attach(Sess())
    return call("GET", "/api/state")[1]["handoffs"]


def test_a_tracked_jobs_row_says_where_to_open_its_session_and_a_hidden_ones_is_empty(env):
    """Nova: `open` (Task 15B) is the agent's open_command filled with the session, for a running, expired or interrupted
    row; empty for a job with no session, one whose id is not a session id, and a provider without an open_command"""
    opened = "hermes chat --resume " + SID
    assert [(r["task_id"], r["status"], r["open"]) for r in open_rows(trusted=True)] == [
        ("c1", "running", opened), ("c2", "running", ""), ("c3", "running", ""), ("f1", "running", ""),
        ("c4", "expired", opened), ("c0", "interrupted", opened)]
    assert list(open_rows(trusted=True)[0]) == ["task_id", "kind", "model", "age_s", "status", "open"]


def test_a_keyless_sessions_rows_have_no_open_and_a_keyless_viewer_gets_no_rows(env):
    """Nova: a page without the access key never shows where a session opens; the drawer itself needs the key"""
    assert all("open" not in r for r in open_rows(trusted=False)) and len(open_rows(trusted=False)) == 6
    status, body = call("GET", "/api/state", key="")
    assert status == 401 and SID not in json.dumps(body)


def test_session_state_labels(env):
    class S:
        wake = None; m = None
        def __init__(self, **ls): self.ls = ls
        def live_status(self): return self.ls
    for ls, want in [({"speaking": True}, "speaking"), ({"replying": True}, "thinking"), ({}, "listening"), ({"in_user_turn": True}, "listening")]:
        drawer.attach(S(**ls)); assert drawer._session_state()["state"] == want


def test_gpu_reads_the_card_that_has_the_counters(tmp_path):
    for card, files in {"card0": {}, "card1": {"mem_info_vram_used": 3 * 2 ** 30, "mem_info_vram_total": 16 * 2 ** 30, "gpu_busy_percent": 37}}.items():
        d = tmp_path / card / "device"; d.mkdir(parents=True)
        for n, v in files.items(): (d / n).write_text(f"{v}\n")
    (tmp_path / "card1-DP-1").mkdir()
    assert drawer.gpu(str(tmp_path)) == {"vram_used_mib": 3072, "vram_total_mib": 16384, "busy_pct": 37}
    assert drawer.gpu(str(tmp_path / "none")) is None


def test_bad_json_is_a_400_and_errors_do_not_leak_text(env, monkeypatch):
    async def go():
        app = web.Application(); drawer.add_routes(app)
        async with TestClient(TestServer(app)) as c:
            r = await c.post(f"/api/settings?ck={KEY}", data="{bad", headers={"Content-Type": "application/json"})
            return r.status
    assert asyncio.run(go()) == 400
    monkeypatch.setattr(drawer, "snapshot", lambda: (_ for _ in ()).throw(RuntimeError("secret path /home/x")))
    st, d = call("GET", "/api/state")
    assert st == 500 and d == {"error": "RuntimeError"}


def test_page_has_the_drawer_and_the_js_parses():
    import shutil, subprocess
    from pathlib import Path
    live = Path(drawer.__file__).parent / "web" / "live"
    html = (live / "index.html").read_text()
    for ident in ("drawerBtn", "drawer", "dSecStatus", "dSecActivity", "dSecAudio", "dSecBehaviour", "dSecSession"): assert f'id="{ident}"' in html
    assert 'src="static/drawer.js"' in html and (live / "drawer.js").exists()
    if shutil.which("node"):
        for js in ("live.js", "drawer.js"): assert subprocess.run(["node", "--check", str(live / js)]).returncode == 0


def test_stacking_order_drawer_above_debug_line_and_restart_overlay_above_drawer():
    import re
    from pathlib import Path
    live = Path(drawer.__file__).parent / "web" / "live"
    css = (live / "live.css").read_text()
    z = lambda sel: int(re.search(re.escape(sel) + r"\{[^}]*z-index:(\d+)", css).group(1))
    dbg = int(re.search(r"audiodbg.*?z-index:(\d+)", (live / "live.js").read_text(), re.S).group(1))
    assert z(".drawer") > dbg and z(".d-backdrop") >= dbg and z(".d-restarting") > z(".drawer")
    js = (live / "drawer.js").read_text()
    assert not re.search(r"//[^\n]*setAttribute\(", js)                       # no statement hidden behind a // comment
    assert 'btn.setAttribute("aria-expanded"' in js


# ---------------------------------------------------------------- mic mute is page-local (never saved), keeps the audio clock running
def test_mic_mute_is_not_a_saved_setting(env):
    assert "ui_mic_mute" not in config.LIVE_SETTINGS and "ui_mic_mute" not in call("GET", "/api/state")[1]["settings"]
    assert "ui_mic_mute" not in config.read_settings(_write(config.settings_path(config.CFG), {"ui_mic_mute": True, "duck_gain": 0.2}))


def _write(p, d):
    p.parent.mkdir(parents=True, exist_ok=True); p.write_text(json.dumps(d)); return p


def test_page_mute_keeps_sending_silence_and_shows_a_pill():
    live = Path(__file__).parent.parent / "src/speakrail/harness/web/live"
    js, drw, html = (live / "live.js").read_text(), (live / "drawer.js").read_text(), (live / "index.html").read_text()
    assert "!NOVA.mute) ws.send" not in js and "NOVA.mute ? new Int16Array" in js         # frames always go; zeros when muted
    assert 'id="micmute"' in html and "micmute" in js and "ui_mic_mute" not in drw + js
    assert 'type === "tool") refresh()' in drw                                           # live tool rows come from the scrubbed snapshot

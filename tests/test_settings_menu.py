"""The one settings menu (the drawer): what the server tells it, and what the page's own scripts do
with that, run in node on a recording DOM built from the real markup (tests/js/menu_run.js)."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import config, harness
from speakrail.harness import drawer

KEY = "menu-test-key-0123456789abcdef"
LIVE = Path(harness.__file__).parent / "web" / "live"
HTML = (LIVE / "index.html").read_text()
MENU_RUN = (Path(__file__).parent / "js" / "menu_run.js").read_text()
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def menu_run(**opt):
    run = subprocess.run(
        ["node", "-e", MENU_RUN, str(LIVE), json.dumps(opt)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, "node failed: " + run.stderr
    return json.loads(run.stdout)


def state(monkeypatch, cfg, tmp_path, session):
    pd = tmp_path / "persona"
    pd.mkdir()
    (pd / "calm.md").write_text("You are calm.\n")
    cfg(persona_dir=str(pd), settings_file=str(tmp_path / "s.json"), home=str(tmp_path / "h"))
    cfg(persona="nova", wake="", wake_on="")
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    monkeypatch.setattr(drawer, "_sess", session)

    async def go():
        app = web.Application()
        drawer.add_routes(app)
        async with TestClient(TestServer(app)) as client:
            reply = await client.get("/api/state", headers={"X-Access-Key": KEY})
            return await reply.json()

    return asyncio.run(go())


class Live:
    wake = None

    def __init__(self, persona):
        self.m = SimpleNamespace(persona=persona)

    def live_status(self):
        return {}


def test_the_state_names_the_persona_the_conversation_runs_as(monkeypatch, cfg, tmp_path):
    out = state(monkeypatch, cfg, tmp_path, Live("calm"))
    assert out["session"]["persona"] == "calm"
    assert out["settings"]["persona"] == "nova"


def test_the_state_says_a_persona_switch_keeps_the_conversation(monkeypatch, cfg, tmp_path):
    out = state(monkeypatch, cfg, tmp_path, Live("calm"))
    assert out["session"]["persona_switch_restarts"] is False


def test_without_a_session_the_state_names_no_running_persona(monkeypatch, cfg, tmp_path):
    out = state(monkeypatch, cfg, tmp_path, None)
    assert out["session"] == {"active": False, "state": "no session"}


# ---------------------------------------------------------------- the buttons that went


def test_the_page_has_no_interrupt_or_reload_asr_button():
    for ident in ("interrupt", "reconnect"):
        assert f'id="{ident}"' not in HTML
    assert "Reconnect ASR" not in HTML and ">Interrupt<" not in HTML


@needs_node
def test_space_still_interrupts_a_running_session():
    out = menu_run(steps=[{"start": True}, {"key": "Space"}])
    assert {"cmd": "interrupt"} in out["wsSent"]


@needs_node
def test_space_without_a_session_sends_nothing():
    out = menu_run(steps=[{"key": "Space"}])
    assert out["wsSent"] == []


@needs_node
def test_the_audio_debug_line_shows_only_with_the_turn_timings():
    hidden = menu_run(show=["audiodbg"], steps=[{"js": "showAudioDbg()"}])
    assert hidden["views"]["audiodbg"]["hidden"] is True
    shown = menu_run(
        saved={"speakrail.showlog": "1"}, show=["audiodbg"], steps=[{"js": "showAudioDbg()"}]
    )
    assert shown["views"]["audiodbg"]["hidden"] is False
    assert shown["views"]["audiodbg"]["text"].startswith("audio:")


# ---------------------------------------------------------------- one menu


def inside_drawer(ident):
    start = HTML.index('id="drawer"')
    end = HTML.index("</aside>", start)  # the drawer's own end: the agent pane is an <aside> too
    return start < HTML.index(f'id="{ident}"') < end


def test_the_options_menu_is_gone_and_its_controls_are_in_the_drawer():
    for ident in ("gear", "panel"):
        assert f'id="{ident}"' not in HTML
    assert "Options" not in HTML
    for ident in ("barge", "search", "showlog"):
        assert HTML.count(f'id="{ident}"') == 1 and inside_drawer(ident), ident
    header = HTML[HTML.index('<header class="top">') : HTML.index("</header>")]
    assert header.count('aria-controls="drawer"') == 1


def test_every_control_of_the_menu_is_there_once():
    controls = ["sVolume", "sDuck", "sChime", "sEcho", "sMute", "sStyle", "sMode", "sWake"]
    controls += ["sPersona", "barge", "search", "showlog", "dNew", "dRestart", "dKey"]
    for ident in controls:
        assert HTML.count(f'id="{ident}"') == 1 and inside_drawer(ident), ident


@needs_node
def test_barge_in_and_search_keep_their_saved_choice_and_ride_the_next_session():
    saved = {"speakrail.barge": "word", "speakrail.search": "off", "speakrail.showlog": "1"}
    out = menu_run(saved=saved, steps=[{"start": True}], show=["barge", "search", "log"])
    assert out["views"]["barge"]["value"] == "word" and out["views"]["search"]["value"] == "off"
    assert out["views"]["log"]["hidden"] is False
    assert "?barge=word&search=off" in out["wsUrls"][0]


@needs_node
def test_a_changed_choice_is_saved_on_the_device():
    steps = [{"change": "barge", "value": "head"}, {"change": "showlog", "checked": True}]
    out = menu_run(steps=steps, show=["log"])
    assert out["saved"]["speakrail.barge"] == "head" and out["saved"]["speakrail.showlog"] == "1"
    assert out["views"]["log"]["hidden"] is False


@needs_node
def test_barge_in_and_search_cannot_change_while_a_session_runs():
    out = menu_run(steps=[{"start": True}], show=["barge", "search", "showlog"])
    views = out["views"]
    assert views["barge"]["disabled"] and views["search"]["disabled"]
    assert not views["showlog"]["disabled"]


def test_the_mic_muted_pill_points_at_the_settings():
    pill = HTML[HTML.index('id="micmute"') :].split(">")[0]
    assert "(Settings)" in pill


# ---------------------------------------------------------------- the server's state, and only that

SETTINGS = {"duck_gain": 0.3, "echo_window_s": 4, "ui_volume": 0.8, "ui_chime_volume": 0.5}
SETTINGS |= {"persona": "nova", "voice": "", "wake_on": True}
SESSION = {"active": True, "state": "listening", "persona": "calm", "busy": False}
SESSION |= {"persona_switch_restarts": False}
STATE = {"settings": SETTINGS, "personas": ["calm", "nova", "noir"], "session": SESSION}
STATE |= {"assistant_name": "Juno", "wake_name": "juno", "gpus": [], "phrase_cache": {}}
SERVER_CONTROLS = ["sWake", "sPersona", "sVolume", "sDuck", "sChime", "sEcho", "dNew"]
PAGE_CONTROLS = ["barge", "search", "showlog", "sMute"]


def with_state(state=None, **opt):
    routes = {"api/state": {"status": 200, "body": state or STATE}}
    routes |= {"POST api/settings": {"status": 200, "body": SETTINGS}}
    routes |= {"POST api/session/new": {"status": 200, "body": {"ok": True}}}
    return menu_run(routes=opt.pop("routes", {}) | routes, **opt)


@needs_node
@pytest.mark.parametrize("wake_on", [True, False])
def test_the_wake_box_shows_what_the_server_says(wake_on):
    state = STATE | {"settings": SETTINGS | {"wake_on": wake_on}}
    wake = with_state(state, show=["sWake"])["views"]["sWake"]
    assert (wake["checked"], wake["indeterminate"], wake["disabled"]) == (wake_on, False, False)


@needs_node
def test_the_context_row_leads_with_the_share_and_the_count_is_quiet():
    session = SESSION | {"ctx_pct": 23, "ctx_tokens": 7400}
    views = with_state(STATE | {"session": session}, show=["dCtx", "dCtxTok"])["views"]
    assert views["dCtx"]["text"] == "23%"
    assert views["dCtxTok"]["text"] == "7.4K tokens"
    quiet = with_state(STATE | {"session": SESSION}, show=["dCtxTok"])["views"]
    assert quiet["dCtxTok"]["text"] == ""


@needs_node
def test_a_bar_grows_by_transform_not_width():
    out = with_state(STATE | {"session": SESSION | {"ctx_pct": 23}}, show=["dCtxBar"])
    bar = out["views"]["dCtxBar"]
    assert bar["style"]["transform"] == "scaleX(0.23)"
    assert "width" not in bar["style"]


@needs_node
def test_before_the_server_answers_no_control_pretends_to_a_value():
    out = menu_run(routes={"api/state": {"down": True}}, show=SERVER_CONTROLS)
    for ident in SERVER_CONTROLS:
        assert out["views"][ident]["disabled"], ident
    assert out["views"]["sWake"]["indeterminate"] and not out["views"]["sWake"]["checked"]


@needs_node
def test_without_the_key_the_server_controls_are_locked_and_say_so():
    routes = {"api/state": {"status": 401, "body": {"error": "access key needed"}}}
    show = [*SERVER_CONTROLS, *PAGE_CONTROLS, "dNote"]
    out = menu_run(routes=routes, keyed="right", steps=[{"dismiss": True}], show=show)
    views = out["views"]
    for ident in SERVER_CONTROLS:
        assert views[ident]["disabled"], ident
    for ident in PAGE_CONTROLS:
        assert not views[ident]["disabled"], ident
    assert views["sWake"]["indeterminate"] and not views["sWake"]["checked"]
    assert [o["text"] for o in views["sPersona"]["options"]] == ["locked: needs the access key"]
    assert "access key" in views["dNote"]["text"]


@needs_node
def test_a_key_that_arrives_unlocks_the_controls():
    locked = {"api/state": {"status": 401, "body": {"error": "access key needed"}}}
    steps = [{"dismiss": True}, {"route": {"api/state": {"status": 200, "body": STATE}}}]
    steps += [{"refresh": True}]
    out = menu_run(routes=locked, keyed="right", steps=steps, show=SERVER_CONTROLS)
    for ident in SERVER_CONTROLS:
        assert not out["views"][ident]["disabled"], ident
    assert out["views"]["sWake"]["checked"] and not out["views"]["sWake"]["indeterminate"]


@needs_node
def test_the_persona_list_is_the_servers_with_the_saved_pick_chosen_and_the_running_one_marked():
    out = with_state(show=["sPersona", "dPersonaNow"])
    options = out["views"]["sPersona"]["options"]
    assert [o["value"] for o in options] == ["calm", "nova", "noir"]
    assert [o["text"] for o in options] == ["calm (now)", "nova", "noir"]
    assert [o["value"] for o in options if o["selected"]] == ["nova"]
    assert out["views"]["dPersonaNow"]["text"] == "Now: calm. The next conversation starts as nova."


@needs_node
def test_a_saved_pick_the_server_no_longer_lists_is_still_shown():
    state = STATE | {"settings": SETTINGS | {"persona": "gone"}}
    options = with_state(state, show=["sPersona"])["views"]["sPersona"]["options"]
    assert [o["value"] for o in options if o["selected"]] == ["gone"]


@needs_node
def test_with_no_session_the_line_says_which_persona_starts():
    state = STATE | {"session": {"active": False, "state": "no session"}}
    out = with_state(state, show=["dPersonaNow"])
    assert out["views"]["dPersonaNow"]["text"] == "The next conversation starts as nova."


@needs_node
def test_picking_a_live_persona_switches_it_with_no_question():
    steps = [{"open": True}, {"change": "sPersona", "value": "noir"}]
    out = with_state(steps=steps, show=["dNote"])
    posts = [(r["url"], r["body"]) for r in out["requests"] if r["method"] == "POST"]
    assert posts == [("api/settings", {"persona": "noir"})]  # no new conversation is started
    assert out["confirms"] == []
    assert out["views"]["dNote"]["text"] == "Now talking as noir."


@needs_node
def test_a_persona_pick_with_no_session_starts_with_the_next_conversation():
    state = STATE | {"session": {"active": False, "state": "no session"}}
    steps = [{"open": True}, {"change": "sPersona", "value": "noir"}]
    out = with_state(state, steps=steps, show=["dNote"])
    posts = [(r["url"], r["body"]) for r in out["requests"] if r["method"] == "POST"]
    assert posts == [("api/settings", {"persona": "noir"})]
    assert out["confirms"] == []
    assert out["views"]["dNote"]["text"] == "noir starts with the next conversation."


@needs_node
def test_a_refused_persona_pick_keeps_the_servers_words_on_screen():
    refused = {"POST api/settings": {"status": 400, "body": {"error": "no persona called 'noir'"}}}
    steps = [{"route": refused}, {"open": True}, {"change": "sPersona", "value": "noir"}]
    out = with_state(steps=steps, show=["dNote"])
    assert out["views"]["dNote"]["text"] == "no persona called 'noir'"
    assert out["confirms"] == []


@needs_node
def test_a_new_conversation_that_fails_keeps_its_error_on_screen():
    failed = {"POST api/session/new": {"status": 500, "body": {"error": "could not start"}}}
    steps = [{"route": failed}, {"open": True}, {"click": "dNew"}]
    out = with_state(steps=steps, show=["dNote"])
    assert out["views"]["dNote"]["text"] == "could not start"


@needs_node
def test_a_late_answer_of_an_older_state_read_does_not_overwrite_a_newer_one():
    old = STATE | {"settings": SETTINGS | {"persona": "nova"}}
    new = STATE | {"settings": SETTINGS | {"persona": "noir"}}
    routes = {"api/state": {"status": 200, "body": old, "gate": True}}
    steps = [{"route": {"api/state": {"status": 200, "body": new}}}, {"refresh": True}]
    steps += [{"release": 0}]
    out = menu_run(routes=routes, steps=steps, show=["sPersona"])
    assert out["views"]["sPersona"]["value"] == "noir"


@needs_node
def test_without_the_key_restart_is_locked_too_and_unlocks_with_it():
    locked = {"api/state": {"status": 401, "body": {"error": "access key needed"}}}
    out = menu_run(routes=locked, keyed="right", steps=[{"dismiss": True}], show=["dRestart"])
    assert out["views"]["dRestart"]["disabled"]
    unlocked = {"api/state": {"status": 200, "body": STATE}}
    steps = [{"dismiss": True}, {"route": unlocked}, {"refresh": True}]
    out = menu_run(routes=locked, keyed="right", steps=steps, show=["dRestart"])
    assert not out["views"]["dRestart"]["disabled"]


@needs_node
def test_restart_stays_usable_when_the_state_cannot_be_read_with_the_key():
    broken = {"api/state": {"status": 500, "body": {"error": "boom"}}}
    out = menu_run(routes=broken, show=["dRestart", "dNew"])
    assert not out["views"]["dRestart"]["disabled"] and out["views"]["dNew"]["disabled"]


@needs_node
def test_the_wake_box_posts_its_new_state():
    steps = [{"open": True}, {"change": "sWake", "checked": False}]
    out = with_state(steps=steps)
    posts = [(r["url"], r["body"]) for r in out["requests"] if r["method"] == "POST"]
    assert posts == [("api/settings", {"wake_on": False})]


VOICES = {"engine": "breeze", "reachable": True, "selected": "amber", "current": "amber"}
VOICES |= {"default": "nova", "persona_voices": {}}
VOICES["voices"] = [
    {"id": "amber", "description": "warm, low", "seconds": 9.5},
    {"id": "nova", "description": "", "seconds": 8.0},
    {"id": "slate", "description": "dry", "seconds": 7.1},
]


def with_voices(voices=None, state=None, steps=(), **opt):
    routes = {"api/voices": {"status": 200, "body": voices or VOICES}}
    routes |= opt.pop("routes", {})
    show = opt.pop("show", ["dVoiceList", "dVoiceBtn", "dVoiceNote"])
    return with_state(state, routes=routes, steps=[{"open": True}, *steps], show=show, **opt)


def rows(view):
    """the voice list's rows: (voice, aria-selected, every text in it)"""

    def texts(node):
        return [node["text"]] if not node["kids"] else [t for k in node["kids"] for t in texts(k)]

    return [(k["data"]["voice"], k["attrs"].get("aria-selected"), texts(k)) for k in view["kids"]]


@needs_node
def test_the_voice_picker_lists_every_voice_after_a_default_with_the_one_in_use_marked():
    out = with_voices(steps=[{"click": "dVoiceBtn"}])
    views = out["views"]
    assert views["dVoiceList"]["hidden"] is False
    assert views["dVoiceBtn"]["text"] == "amber" and not views["dVoiceBtn"]["disabled"]
    assert rows(views["dVoiceList"]) == [
        ("", "false", ["Default", "nova, as the server started"]),
        ("amber", "true", ["amber", "warm, low", "now"]),
        ("nova", "false", ["nova"]),
        ("slate", "false", ["slate", "dry"]),
    ]


@needs_node
def test_with_no_pick_the_default_row_is_the_chosen_one():
    voices = VOICES | {"selected": "nova", "current": "nova"}
    picked = [r[0] for r in rows(with_voices(voices)["views"]["dVoiceList"]) if r[1] == "true"]
    assert picked == [""]


@needs_node
def test_the_voices_are_asked_for_when_the_menu_opens_not_before():
    closed = with_state(routes={"api/voices": {"status": 200, "body": VOICES}})
    assert [r["url"] for r in closed["requests"] if r["url"].startswith("api/")] == ["api/state"]
    opened = with_voices()
    assert "api/voices" in [r["url"] for r in opened["requests"]]


@needs_node
def test_picking_a_voice_posts_it_and_reads_the_list_again():
    out = with_voices(steps=[{"click": "dVoiceBtn"}, {"click": "slate"}])
    calls = [(r["method"], r["url"], r["body"]) for r in out["requests"]]
    assert ("POST", "api/settings", {"voice": "slate"}) in calls
    after = calls[calls.index(("POST", "api/settings", {"voice": "slate"})) :]
    assert ("GET", "api/voices", None) in after
    assert out["views"]["dVoiceNote"]["text"] == "slate speaks from the next reply."


@needs_node
def test_the_default_row_resets_the_voice():
    out = with_voices(steps=[{"click": "dVoiceBtn"}, {"click": ""}])
    posts = [(r["url"], r["body"]) for r in out["requests"] if r["method"] == "POST"]
    assert posts == [("api/settings", {"voice": None})]


@needs_node
def test_a_refused_voice_shows_the_servers_words():
    refused = {"POST api/settings": {"status": 400, "body": {"error": "no voice called 'slate'"}}}
    steps = [{"route": refused}, {"click": "dVoiceBtn"}, {"click": "slate"}]
    out = with_voices(steps=steps)
    assert out["views"]["dVoiceNote"]["text"] == "no voice called 'slate'"


@needs_node
def test_a_voice_server_that_cannot_be_reached_is_said_and_there_is_no_list_to_open():
    voices = VOICES | {"reachable": False, "voices": []}
    out = with_voices(voices, steps=[{"click": "dVoiceBtn"}])
    assert out["views"]["dVoiceNote"]["text"] == "The voice server cannot be reached."
    assert out["views"]["dVoiceBtn"]["disabled"] and out["views"]["dVoiceList"]["hidden"]


@needs_node
def test_without_the_key_the_phrase_progress_line_goes_too():
    cache = {"slate": {"rendered": 120, "total": 414, "state": "rendering"}}
    locked = {"api/state": {"status": 401, "body": {"error": "access key needed"}}}
    steps = [{"route": locked}, {"refresh": True}]
    out = with_voices(state=STATE | {"phrase_cache": cache}, steps=steps, show=["dVoiceCache"])
    assert out["views"]["dVoiceCache"]["text"] == ""


@needs_node
def test_a_late_answer_of_an_older_voice_read_does_not_overwrite_a_newer_one():
    old = VOICES | {"current": "amber", "selected": "amber"}
    new = VOICES | {"current": "slate", "selected": "slate"}
    routes = {"api/voices": {"status": 200, "body": old, "gate": True}}
    steps = [{"route": {"api/voices": {"status": 200, "body": new}}}]
    # the drawer reads the voices each time it opens
    steps += [{"click": "dClose"}, {"open": True}, {"release": 0}]
    out = with_voices(routes=routes, steps=steps)
    assert out["views"]["dVoiceBtn"]["text"] == "slate"


@needs_node
def test_an_engine_with_one_voice_has_nothing_to_pick():
    voices = VOICES | {"engine": "pocket", "voices": [VOICES["voices"][1]], "selected": "nova"}
    out = with_voices(voices | {"current": "nova"})
    assert out["views"]["dVoiceBtn"]["disabled"]
    assert out["views"]["dVoiceNote"]["text"] == "This speech engine has one voice."


@needs_node
def test_without_the_key_the_voice_picker_is_locked():
    locked = {"api/voices": {"status": 401, "body": {"error": "access key needed"}}}
    out = with_voices(routes=locked)
    assert out["views"]["dVoiceBtn"]["disabled"] and out["views"]["dVoiceBtn"]["text"] == "locked"


@needs_node
def test_a_voice_being_rendered_shows_its_progress_and_a_failed_one_says_so():
    cache = {"slate": {"rendered": 120, "total": 414, "state": "rendering"}}
    cache |= {"amber": {"rendered": 3, "total": 414, "state": "failed"}}
    cache |= {"nova": {"rendered": 414, "total": 414, "state": "done"}}
    out = with_voices(state=STATE | {"phrase_cache": cache}, steps=[{"click": "dVoiceBtn"}])
    by_voice = {r[0]: r[2] for r in rows(out["views"]["dVoiceList"])}
    assert "learning common phrases: 120 / 414" in by_voice["slate"]
    assert "could not learn its common phrases" in by_voice["amber"]
    assert by_voice["nova"] == ["nova"]
    view = with_voices(state=STATE | {"phrase_cache": cache}, show=["dVoiceCache"])["views"]
    assert view["dVoiceCache"]["text"] == (
        "slate is learning its common phrases (120 / 414): its first words are a little slower"
        " until then."
    )


@needs_node
def test_a_persona_with_its_own_voice_is_named():
    voices = VOICES | {"current": "slate", "persona_voices": {"calm": "slate"}}
    out = with_voices(voices)
    assert out["views"]["dVoiceBtn"]["text"] == "slate"
    assert out["views"]["dVoiceNote"]["text"] == "calm speaks as slate while it runs."


# ---------------------------------------------------------------- every gpu

LONG = "AMD Radeon Example Graphics Card With A Very Long Marketing Name 16 GB Edition"
CARD_A = {"name": "AMD Radeon Example", "vendor": "amd", "pci_slot": "0000:01:00.0", "used_gb": 3.0}
CARD_A |= {"total_gb": 16.0, "busy_pct": 37, "temperature_c": 61, "power_w": 180.5}
CARD_B = {"name": "NVIDIA GeForce Example", "vendor": "nvidia", "pci_slot": "0000:02:00.0"}
CARD_B |= {"used_gb": 1.25, "total_gb": 6.0, "busy_pct": 4}
CARD_C = {"name": "Intel Example", "vendor": "intel", "pci_slot": "0000:03:00.0"}
ENGINES = {"llm": {"role": "llm", "state": "ready", "error": "", "memory_gib": 9.2, "gb": 9.2}}
ENGINES["llm"]["gpu"] = "AMD Radeon Example"
ENGINES["asr"] = {"role": "asr", "state": "ready", "error": "", "memory_gib": 1.1, "gb": 1.1}
ENGINES["asr"]["gpu"] = "NVIDIA GeForce Example"
ENGINES["tts"] = {"role": "tts", "state": "ready", "error": "", "memory_gib": 0.4, "gb": 0.4}
ENGINES["tts"]["gpu"] = ""
CONTROL = {"state": "ready", "reason": "", "engines": ENGINES, "gpus": [CARD_A, CARD_B, CARD_C]}
CONTROL |= {"machine": {"free_gib": 13.0, "total_gib": 16.0}, "peak_gib": 12.5, "warning": ""}
CONTROL |= {"error": "", "idle_in_s": None, "sessions": 1, "idle_offload_s": 0}


def all_texts(node):
    """every non-empty text of a node's leaves, in order"""
    out = [node["text"]] if not node["kids"] and node["text"] else []
    for kid in node["kids"]:
        out += all_texts(kid)
    return out


def gpu_view(cards, control=CONTROL, steps=({"open": True},), show=("dGpus",)):
    state = STATE | {"gpus": cards}
    routes = {"v1/control/status": {"status": 200, "body": control}}
    return with_state(state, routes=routes, steps=list(steps), show=list(show))


@needs_node
def test_the_drawer_has_a_row_for_every_card_with_what_it_gives():
    blocks = gpu_view([CARD_A, CARD_B, CARD_C])["views"]["dGpus"]["kids"]
    assert [all_texts(b) for b in blocks] == [
        ["AMD Radeon Example", "3.0 / 16 GB", "busy 37% 61 °C 181 W", "llm 9.2 GB"],
        ["NVIDIA GeForce Example", "1.3 / 6 GB", "busy 4%", "asr 1.1 GB"],
        ["Intel Example", "no readings"],
        ["not on a listed card", "tts 0.4 GB"],
    ]


@needs_node
def test_a_long_card_name_keeps_its_whole_name_as_a_title():
    card = CARD_A | {"name": LONG}
    block = gpu_view([card])["views"]["dGpus"]["kids"][0]
    name = block["kids"][0]["kids"][0]
    assert name["text"] == LONG and name["title"] == LONG and "d-gpu-name" in name["cls"]


@needs_node
def test_a_card_folds_to_one_line_and_unfolds_its_readings_and_engines():
    card = gpu_view([CARD_A])["views"]["dGpus"]["kids"][0]
    assert card["tag"] == "details" and card["open"] is False
    summary, more = card["kids"]
    assert summary["tag"] == "summary"
    assert [k["text"] for k in summary["kids"] if k["text"]] == [
        "AMD Radeon Example",
        "3.0 / 16 GB",
    ]
    assert more["cls"].startswith("d-gpu-more")


@needs_node
def test_a_card_with_nothing_to_unfold_has_no_arrow():
    card = gpu_view([CARD_C])["views"]["dGpus"]["kids"][0]
    assert card["tag"] == "details" and "bare" in card["cls"]
    assert len(card["kids"]) == 1


@needs_node
def test_a_card_stays_open_across_the_three_second_redraw():
    steps = [{"open": True}, {"gtoggle": 0}, {"refresh": True}]
    card = gpu_view([CARD_A], steps=steps)["views"]["dGpus"]["kids"][0]
    assert card["open"] is True


@needs_node
def test_the_drawer_asks_for_engine_memory_only_while_it_is_open():
    closed = gpu_view([CARD_A], steps=())
    status = [r["url"] for r in closed["requests"] if r["url"].startswith("v1/")]
    assert status and all("memory=1" not in u for u in status)
    opened = gpu_view([CARD_A])
    assert any("memory=1" in r["url"] for r in opened["requests"] if r["url"].startswith("v1/"))


@needs_node
def test_an_older_server_without_the_card_list_still_shows_its_one_gpu():
    state = STATE | {"gpu": {"vram_used_mib": 2048, "vram_total_mib": 16384, "busy_pct": 12}}
    state.pop("gpus")
    out = with_state(state, steps=[{"open": True}], show=["dGpus"])
    assert [all_texts(b) for b in out["views"]["dGpus"]["kids"]] == [
        ["GPU", "2.0 / 16 GB", "busy 12%"]
    ]


@needs_node
def test_the_engines_menu_says_what_is_free_on_every_card_and_where_each_engine_runs():
    steps = [{"click": "engines"}]
    out = gpu_view([], steps=steps, show=("engNote", "engRows"))
    note = out["views"]["engNote"]["text"]
    assert note.startswith(
        "AMD Radeon Example: 13.0 of 16 GB free. NVIDIA GeForce Example: 4.8 of 6 GB free."
    )
    assert "The stack peaks at 12.5 GB." in note
    rows = [all_texts(r) for r in out["views"]["engRows"]["kids"]]
    assert rows == [
        ["llm", "ready", "9.2 GB", "AMD Radeon Example"],
        ["asr", "ready", "1.1 GB", "NVIDIA GeForce Example"],
        ["tts", "ready", "0.4 GB"],
    ]


@needs_node
def test_the_engines_menu_of_a_server_without_cards_says_what_the_machine_has_free():
    control = CONTROL | {"gpus": []}
    out = gpu_view([], control=control, steps=[{"click": "engines"}], show=("engNote",))
    assert out["views"]["engNote"]["text"].startswith("13.0 of 16 GB free.")


# ---------------------------------------------------------------- thinking sounds and voice moods


THINKING = SETTINGS | {"thinking_sounds": True, "thinking_sounds_loaded": True}
THINKING |= {"thinking_delay_s": 0.6, "voice_moods": True, "voice_moods_loaded": True}
THINKING_ROWS = ["dThinkRow", "dThinkDelayRow", "dMoodsRow"]


def test_the_drawer_has_a_thinking_sounds_and_a_voice_moods_switch():
    for ident in [*THINKING_ROWS, "sThink", "sThinkDelay", "oThinkDelay", "sMoods", "dMoodsNote"]:
        assert HTML.count(f'id="{ident}"') == 1 and inside_drawer(ident), ident


@pytest.mark.parametrize("value", [0.2, 1.0, 3.0, 2])
def test_the_thinking_delay_setting_takes_a_number_in_its_range(value):
    assert config.check_setting("thinking_delay_s", value) == float(value)


@pytest.mark.parametrize("bad", [0.1, 3.1, 0, "1.0", True, None, [1]])
def test_a_thinking_delay_out_of_range_or_not_a_number_is_refused(bad):
    with pytest.raises(ValueError):
        config.check_setting("thinking_delay_s", bad)


@needs_node
def test_the_thinking_and_moods_switches_show_what_the_server_says():
    show = ["sThink", "sThinkDelay", "oThinkDelay", "sMoods", *THINKING_ROWS]
    views = with_state(STATE | {"settings": THINKING}, show=show)["views"]
    assert views["sThink"]["checked"] is True and not views["sThink"]["disabled"]
    assert views["sThinkDelay"]["value"] == "0.6" and views["oThinkDelay"]["text"] == "0.6 s"
    assert views["sMoods"]["checked"] is True and not views["sMoods"]["disabled"]
    assert all(not views[i]["hidden"] for i in THINKING_ROWS)


@needs_node
def test_without_their_plugins_the_thinking_and_moods_rows_are_hidden():
    out = with_state(STATE, show=THINKING_ROWS)
    assert all(out["views"][i]["hidden"] for i in THINKING_ROWS)


@needs_node
def test_the_filler_delay_is_disabled_while_thinking_sounds_is_off():
    state = STATE | {"settings": THINKING | {"thinking_sounds": False}}
    views = with_state(state, show=["sThink", "sThinkDelay"])["views"]
    assert views["sThink"]["checked"] is False and views["sThinkDelay"]["disabled"] is True


@needs_node
def test_the_thinking_and_moods_switches_post_their_new_state():
    steps = [{"open": True}, {"change": "sThink", "checked": False}]
    steps += [{"change": "sMoods", "checked": True}]
    out = with_state(STATE | {"settings": THINKING}, steps=steps)
    posts = [(r["url"], r["body"]) for r in out["requests"] if r["method"] == "POST"]
    assert posts == [
        ("api/settings", {"thinking_sounds": False}),
        ("api/settings", {"voice_moods": True}),
    ]


@needs_node
def test_the_filler_delay_slider_posts_its_value():
    steps = [{"open": True}, {"change": "sThinkDelay", "value": 1.5}, {"timers": True}]
    out = with_state(STATE | {"settings": THINKING}, steps=steps)
    posts = [(r["url"], r["body"]) for r in out["requests"] if r["method"] == "POST"]
    assert posts == [("api/settings", {"thinking_delay_s": 1.5})]


@needs_node
def test_voice_moods_is_off_on_another_engine_and_says_why():
    state = STATE | {"settings": THINKING}
    pocket = with_voices(VOICES | {"engine": "pocket"}, state=state, show=["sMoods", "dMoodsNote"])
    assert pocket["views"]["sMoods"]["disabled"] is True
    assert pocket["views"]["dMoodsNote"]["text"] == "Breeze voices only"
    breeze = with_voices(state=state, show=["sMoods", "dMoodsNote"])
    assert breeze["views"]["sMoods"]["disabled"] is False
    assert breeze["views"]["dMoodsNote"]["text"] == ""


# ---------------------------------------------------------------- layout


def css_rule(selector):
    """the declarations of the first rule whose selector list is exactly `selector`"""
    css = (LIVE / "live.css").read_text()
    for block in css.split("}"):
        head, _, body = block.rpartition("{")
        if head.split("*/")[-1].strip().split("{")[-1].strip() == selector:
            return dict(d.split(":", 1) for d in body.split(";") if ":" in d)
    raise AssertionError(f"no rule {selector}")


def test_the_drawers_close_button_is_a_fixed_square_the_head_cannot_stretch():
    rule = css_rule(".d-head #dClose")
    assert rule["width"] == rule["height"] == "32px"
    assert rule["flex"] == "none" and rule["align-self"] == "center"


def test_the_header_keeps_its_width_when_the_drawer_opens():
    css = (LIVE / "live.css").read_text()
    wide = css[css.index("@media (min-width:901px)") :].split("\n")[0]
    assert "body.d-open{padding-right:380px}" in wide
    assert "body.d-open .top{margin-right:-380px}" in wide


def test_the_status_pills_move_left_of_the_open_drawer_on_wide_screens():
    css = (LIVE / "live.css").read_text()
    wide = css[css.index("@media (min-width:901px)") :].split("\n")[0]
    assert "body.d-open .status{margin-right:380px}" in wide


@needs_node
def test_every_request_of_the_menu_carries_the_access_key():
    steps = [{"open": True}, {"change": "sPersona", "value": "noir"}]
    steps += [{"click": "dNew"}, {"change": "sWake", "checked": False}, {"refresh": True}]
    steps += [{"click": "dVoiceBtn"}, {"click": "slate"}]
    routes = {"api/voices": {"status": 200, "body": VOICES}}
    out = with_state(steps=steps, keyed="k-right", stored="k-right", routes=routes)
    assert {"api/state", "api/settings", "api/session/new", "api/voices"} <= {
        r["url"] for r in out["requests"]
    }
    # not the menu's: the engine API (v1/) and the voice page asking whether the coding module is
    # on (agent/info, no key needed)
    menu = [r for r in out["requests"] if not r["url"].startswith(("v1/", "agent/info"))]
    assert {r["key"] for r in menu} == {"k-right"}

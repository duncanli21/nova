"""The page's access-key popup (access.js), run in node against the page's real markup, and what the
voice websocket and the drawer do with the key it keeps. There is no browser here: what these cannot
show is how the dialog looks and whether a real browser's storage behaves as the stand-in does."""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import server_args  # noqa: E402
from speakrail import harness  # noqa: E402
from speakrail.harness import server  # noqa: E402

LIVE = Path(harness.__file__).parent / "web" / "live"
JS = Path(__file__).parent / "js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

KEY = "right-key-4471"
WRONG = "wrong-key-9902"
DISMISSED = "assistant.access_key_dismissed"
STORE = "assistant.access_key"


def node(script, opts):
    run = subprocess.run(
        ["node", "-e", (JS / script).read_text(), str(LIVE), json.dumps(opts)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, "node failed: " + run.stderr
    return json.loads(run.stdout)


def page(**opts):
    return node("access_run.js", {"accepts": KEY, **opts})


def probes(out):
    return [f["given"] for f in out["fetches"]]


# ---------------------------------------------------------------- asking


def test_a_page_with_no_key_asks_for_one_and_has_none_meanwhile():
    out = page()
    assert out["dialogOpen"] and out["key"] == "" and not out["ready"]
    assert probes(out) == [""] and out["storage"] == {}


def test_a_server_that_needs_no_key_never_shows_the_dialog():
    out = page(open=True)
    assert not out["dialogOpen"] and out["ready"] and out["needed"] is False
    assert out["key"] == "" and probes(out) == [""]


def test_a_wrong_key_is_refused_with_a_message_and_not_stored():
    out = page(steps=[{"submit": WRONG}])
    assert out["error"] == "That is not the right key."
    assert out["dialogOpen"] and out["key"] == "" and out["storage"] == {}
    assert probes(out) == ["", WRONG]


def test_the_server_is_asked_before_anything_is_stored():
    out = page(steps=[{"submit": WRONG}, {"submit": KEY}])
    assert probes(out) == ["", WRONG, KEY]
    assert out["after"][0]["dialogOpen"] and out["storage"] == {STORE: KEY}


def test_the_right_key_is_remembered_on_this_device_by_default():
    out = page(steps=[{"submit": f"  {KEY}\n"}])
    assert out["storage"] == {STORE: KEY} and out["key"] == KEY and out["has"]
    assert not out["dialogOpen"] and out["ready"] and out["changes"] == 1
    assert out["inputValue"] == ""


def test_with_remember_off_the_key_is_kept_for_this_tab_only():
    out = page(steps=[{"submit": KEY, "remember": False}])
    assert out["key"] == KEY and out["storage"] == {} and out["session"] == {STORE: KEY}


def test_remember_off_also_clears_a_key_kept_from_before():
    out = page(stored=WRONG, steps=[{"submit": KEY, "remember": False}])
    assert out["key"] == KEY and out["storage"] == {} and out["session"] == {STORE: KEY}


def test_a_key_kept_for_the_tab_is_used_on_a_reload_of_the_tab():
    out = page(session={STORE: KEY})
    assert out["key"] == KEY and out["shown"] == 0


def test_an_empty_answer_asks_nothing_of_the_server():
    out = page(steps=[{"submit": "   "}])
    assert out["error"] == "Type the access key." and probes(out) == [""]


def test_a_server_that_is_slowing_guesses_down_is_said_to_and_nothing_is_stored():
    out = page(wait=WRONG, steps=[{"submit": WRONG}])
    assert out["error"] == "Too many tries. Wait a minute, then try again."
    assert out["storage"] == {} and out["key"] == ""


def test_an_unreachable_server_gets_no_dialog_and_nothing_stored():
    out = page(down=True)
    assert not out["dialogOpen"] and out["key"] == "" and out["storage"] == {}


def test_dismissing_the_dialog_leaves_plain_voice_mode():
    out = page(steps=[{"cancel": True}])
    assert not out["dialogOpen"] and out["ready"]
    assert out["key"] == "" and not out["has"] and out["storage"] == {}


def test_not_now_is_remembered_for_the_tab_so_a_reload_does_not_ask_again():
    first = page(steps=[{"cancel": True}])
    assert first["session"] == {DISMISSED: "1"}
    again = page(session=first["session"])
    assert again["shown"] == 0 and again["key"] == "" and again["ready"]


def test_a_key_entered_later_clears_the_not_now():
    out = page(session={DISMISSED: "1"}, steps=[{"ask": True}, {"submit": KEY}])
    assert DISMISSED not in out["session"] and out["key"] == KEY


def test_a_second_ask_while_the_dialog_is_open_is_the_same_dialog():
    out = page(steps=[{"ask": True}, {"ask": True}])
    assert out["shown"] == 1 and out["dialogOpen"]


def test_the_dialog_can_be_opened_again_after_it_was_dismissed():
    out = page(steps=[{"cancel": True}, {"ask": True}])
    assert out["dialogOpen"] and out["after"][0]["dialogOpen"] is False


# ---------------------------------------------------------------- the saved key


def test_a_saved_key_the_server_accepts_is_used_without_asking():
    out = page(stored=KEY)
    assert out["key"] == KEY and not out["dialogOpen"] and out["ready"]
    assert probes(out) == ["", KEY]


def test_a_saved_key_the_server_refuses_is_forgotten_and_the_dialog_asks():
    out = page(stored=WRONG)
    assert out["storage"] == {} and out["dialogOpen"] and out["key"] == ""


def test_a_saved_key_is_kept_while_the_server_cannot_be_reached():
    out = page(stored=KEY, down=True)
    assert out["storage"] == {STORE: KEY} and out["key"] == KEY and not out["dialogOpen"]


def test_forgetting_the_key_removes_it_from_the_device_and_the_page():
    out = page(stored=KEY, steps=[{"forget": True}])
    assert out["storage"] == {} and out["key"] == "" and not out["has"] and out["changes"] == 1


# ---------------------------------------------------------------- ?ck= in the address


def test_a_key_in_the_address_works_and_is_taken_out_of_the_address_bar():
    out = page(search=f"?ck={KEY}")
    assert out["key"] == KEY and not out["dialogOpen"]
    assert out["replaced"] == ["/live/"]
    assert out["storage"] == {STORE: KEY}  # the address no longer carries it for the next load


def test_other_parts_of_the_address_stay():
    out = page(search=f"?drawer=1&ck={KEY}&x=2")
    assert out["replaced"] == ["/live/?drawer=1&x=2"]


def test_a_wrong_key_in_the_address_is_removed_too_and_not_stored():
    out = page(search=f"?ck={WRONG}")
    assert out["replaced"] == ["/live/"] and out["storage"] == {}
    assert out["dialogOpen"] and out["key"] == ""


def test_a_wrong_key_in_the_address_falls_back_to_the_saved_one_that_checks_out():
    out = page(search=f"?ck={WRONG}", stored=KEY)
    assert out["key"] == KEY and out["shown"] == 0 and out["storage"] == {STORE: KEY}


def test_a_wrong_key_in_the_address_and_a_wrong_saved_one_asks():
    out = page(search=f"?ck={WRONG}", stored="another-old-key")
    assert out["dialogOpen"] and out["key"] == "" and out["storage"] == {}


def test_an_address_with_no_key_is_left_alone():
    assert page(search="?drawer=1", open=True)["replaced"] == []


# ---------------------------------------------------------------- the websocket and the drawer


def page_run(**opts):
    return node("page_run.js", {"messages": [], "state": {}, "start": True, **opts})


def test_the_voice_websocket_carries_the_saved_key():
    out = page_run(access={"stored": KEY, "accepts": KEY})
    assert len(out["wsUrls"]) == 1
    assert dict(parse_qsl(urlsplit(out["wsUrls"][0]).query))["ck"] == KEY


def test_the_websocket_trust_follows_the_key_the_page_kept(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    server_args(monkeypatch)

    def trusted(url):
        query = dict(parse_qsl(urlsplit(url).query))
        return server.micro_cfg(query, SimpleNamespace(silence_ms=1000)).trusted

    kept = page_run(access={"stored": KEY, "accepts": KEY})["wsUrls"][0]
    plain = page_run(access={"open": True, "accepts": KEY})["wsUrls"][0]
    assert (trusted(kept), trusted(plain)) == (True, False)


def test_a_page_with_no_accepted_key_opens_no_voice_websocket_until_the_dialog_is_answered():
    out = page_run(access={"stored": WRONG, "accepts": KEY})
    assert out["wsUrls"] == []


def test_a_server_that_needs_no_key_gets_a_websocket_with_none():
    out = page_run(access={"open": True, "accepts": KEY})
    assert len(out["wsUrls"]) == 1 and "ck=" not in out["wsUrls"][0]


def drawer(**opts):
    return node("panel_run.js", {"state": {"panels": []}, **opts})


def test_the_drawer_calls_carry_the_saved_key_in_a_header_not_the_address():
    out = drawer(keyed=KEY, stored=KEY)
    assert [(f["url"], f["key"]) for f in out["heads"]] == [("api/state", KEY)]


def test_the_restart_poll_carries_the_key_in_a_header_too():
    out = drawer(keyed=KEY, stored=KEY, restart=True)
    polls = [f for f in out["heads"] if f["url"] == "api/state"]
    assert (
        len(polls) >= 3
    )  # the first load, the poll that finds it down, the poll that finds it back
    assert all(f["key"] == KEY for f in polls)
    assert not any("ck=" in f["url"] for f in out["fetches"])


def test_the_drawer_offers_to_forget_a_saved_key_and_to_enter_one_when_there_is_none():
    kept = drawer(keyed=KEY, stored=KEY)["keyButton"]
    assert kept == {"hidden": False, "text": "Forget key on this device"}
    none = drawer(keyed=KEY, dismiss=True)["keyButton"]
    assert none == {"hidden": False, "text": "Enter access key"}


def test_a_server_that_needs_no_key_has_no_key_button():
    assert drawer()["keyButton"]["hidden"] is True


# ---------------------------------------------------------------- the key is never in the page


PAGE_FILES = ("/", "/live/", "/static/access.js", "/static/live.js", "/static/drawer.js")


def test_neither_the_page_nor_its_scripts_carry_a_key(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)

    async def get_all():
        app = web.Application()
        server.add_page_routes(app)
        seen = []
        async with TestClient(TestServer(app)) as client:
            for path in (
                "/",
                "/live/",
                "/static/access.js",
                "/static/live.js",
                "/static/drawer.js",
            ):
                seen.append(await (await client.get(path)).text())
        return seen

    for text in asyncio.run(get_all()):
        assert KEY not in text


def test_the_page_scripts_never_write_the_key_to_the_console_or_the_page():
    source = (LIVE / "access.js").read_text()
    assert "console." not in source and "innerHTML" not in source and "alert(" not in source
    assert "textContent = key" not in source and "textContent = given" not in source


# ------------------------------------------------ a changed key reconnects the voice session


def test_forgetting_the_key_between_turns_opens_a_new_session_at_once():
    out = page_run(live=True, access={"stored": KEY, "accepts": KEY}, change={})
    assert len(out["wsUrls"]) == 2 and out["closed"] == 1
    assert "ck=" in out["wsUrls"][0] and "ck=" not in out["wsUrls"][1]


def test_a_key_changed_while_a_reply_plays_waits_for_the_end_of_the_reply():
    speaking = {"type": "reply_delta", "text": "Hel"}
    mid = page_run(live=True, access={"stored": KEY, "accepts": KEY}, change={"before": [speaking]})
    assert len(mid["wsUrls"]) == 1  # nothing cut off
    done = page_run(
        live=True,
        access={"stored": KEY, "accepts": KEY},
        change={"before": [speaking], "after": [{"type": "reply_end"}]},
    )
    assert len(done["wsUrls"]) == 2 and "ck=" not in done["wsUrls"][1]


def test_a_key_answered_before_start_does_not_restart_the_session_after_its_first_reply():
    """The dialog is answered on page load, then the user taps Start: one session, kept."""
    out = page_run(
        start=False,
        live=True,
        access={"open": True, "accepts": KEY},
        steps=[
            {"forget": True},  # the key changed while no session ran
            {"start": True},
            {"msg": {"type": "reply_delta", "text": "Hi"}},
            {"msg": {"type": "reply_end"}},
            {"tick": True},
        ],
    )
    assert len(out["wsUrls"]) == 1 and out["closed"] == 0


PLAYING = "playCtx.currentTime = 1; playCursor = 5; sources = [{ stop() { stopped += 1; } }];"
PLAYED = "playCtx.currentTime = 6; sources = [];"


def test_a_key_change_waits_for_the_audio_to_finish_playing_not_for_reply_end():
    out = page_run(
        live=True,
        access={"stored": KEY, "accepts": KEY},
        steps=[
            {"js": "var stopped = 0;"},
            {"msg": {"type": "reply_delta", "text": "Hi"}},
            {"msg": {"type": "reply_end"}},  # synthesized; the audio is still queued
            {"js": PLAYING},
            {"forget": True},
            {"tick": True},
            {"tick": True},
        ],
    )
    assert len(out["wsUrls"]) == 1 and out["closed"] == 0  # not replaced yet
    assert out["queuedAudioStopped"] == 0


def test_the_new_session_starts_once_the_queued_audio_has_played():
    out = page_run(
        live=True,
        access={"stored": KEY, "accepts": KEY},
        steps=[
            {"js": "var stopped = 0;"},
            {"msg": {"type": "reply_delta", "text": "Hi"}},
            {"msg": {"type": "reply_end"}},
            {"js": PLAYING},
            {"forget": True},
            {"tick": True},
            {"js": PLAYED},
            {"tick": True},
        ],
    )
    assert len(out["wsUrls"]) == 2 and "ck=" not in out["wsUrls"][1]


def test_an_address_key_the_server_is_slowing_does_not_hide_a_saved_one_that_checks_out():
    out = page(search=f"?ck={WRONG}", stored=KEY, wait=WRONG)
    assert out["key"] == KEY and out["shown"] == 0


def test_an_address_key_that_cannot_be_checked_is_kept_when_the_saved_one_is_refused():
    out = page(search=f"?ck={KEY}", stored="old-refused-key", wait=KEY)
    assert out["key"] == KEY and out["storage"] == {}

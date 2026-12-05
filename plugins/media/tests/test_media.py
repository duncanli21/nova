"""The media tools against a fake `playerctl`: what runs, what the model is told, and every way
it can go wrong (no program, no player, a player that hangs or cannot change its volume)."""

import asyncio
import sys
import time

import pytest
from speakrail.plugin_api.testing import call_tool

from .conftest import PACKAGE, context, player


def run(plugin, name, ctx=None, **arguments):
    ctx = ctx or context()
    return asyncio.run(call_tool(plugin, name, ctx, **arguments))


def test_the_two_tools_are_registered_in_order_and_neither_waits(plugin):
    assert list(plugin.tools) == ["media_control", "media_now_playing"]
    assert [t.stateful for t in plugin.tools.values()] == [False, False]


@pytest.mark.parametrize(
    ("action", "command"),
    [
        ("play", "play"),
        ("pause", "pause"),
        ("toggle", "play-pause"),
        ("next", "next"),
        ("previous", "previous"),
    ],
)
def test_each_transport_action_runs_one_playerctl_command(plugin, fake_playerctl, action, command):
    fake_playerctl.set(player("spotify"))
    result = run(plugin, "media_control", action=action)
    assert list(result.items()) == [
        ("action", action),
        ("player", "spotify"),
        ("volume", None),
        ("say", "Say it is done in a few words."),
    ]
    assert fake_playerctl.commands() == [["-p", "spotify", command]]


def test_pause_changes_the_player_and_toggle_flips_it(plugin, fake_playerctl):
    fake_playerctl.set(player("vlc"))
    run(plugin, "media_control", action="pause")
    assert fake_playerctl.player("vlc")["status"] == "Paused"
    run(plugin, "media_control", action="toggle")
    assert fake_playerctl.player("vlc")["status"] == "Playing"


def test_the_words_a_model_half_remembers_are_read_as_the_action(plugin, fake_playerctl):
    fake_playerctl.set(player("vlc"))
    for word in ("Skip", "play-pause", "resume", "louder", "set volume"):
        result = run(plugin, "media_control", action=word, level=40)
        assert "error" not in result, word


def test_volume_up_and_down_move_by_the_step_and_report_the_new_percent(plugin, fake_playerctl):
    fake_playerctl.set(player("spotify", volume=0.5))
    up = run(plugin, "media_control", ctx=context(volume_step=0.2), action="volume_up")
    assert list(up.items()) == [
        ("action", "volume_up"),
        ("player", "spotify"),
        ("volume", 70),
        ("say", "Say the new volume as a percent."),
    ]
    down = run(plugin, "media_control", action="volume_down")  # the default step, 0.1
    assert down["volume"] == 60
    assert ["-p", "spotify", "volume", "0.2+"] in fake_playerctl.calls
    assert ["-p", "spotify", "volume", "0.1-"] in fake_playerctl.calls


def test_volume_set_takes_a_percent_and_refuses_a_missing_or_wild_level(plugin, fake_playerctl):
    fake_playerctl.set(player("spotify"))
    assert run(plugin, "media_control", action="volume_set", level="35%")["volume"] == 35
    assert run(plugin, "media_control", action="volume_set", level=100)["volume"] == 100
    for bad in (None, "", "loud", -1, 101, "nan"):
        result = run(plugin, "media_control", action="volume_set", level=bad)
        assert list(result) == ["error", "say"], bad
        assert result["error"] == "no volume level given"


def test_a_player_that_cannot_change_volume_gets_a_fixed_answer(plugin, fake_playerctl):
    fake_playerctl.set(player("mpv", novolume=True))
    result = run(plugin, "media_control", action="volume_up")
    assert result["error"] == "that player cannot change its volume"


def test_an_unknown_action_is_refused_without_running_playerctl(plugin, fake_playerctl):
    fake_playerctl.set(player("vlc"))
    assert run(plugin, "media_control", action="buy")["error"] == "unknown action"
    assert run(plugin, "media_control")["error"] == "unknown action"
    assert fake_playerctl.calls == []


def test_with_no_player_running_it_says_nothing_is_playing(plugin, fake_playerctl):
    result = run(plugin, "media_control", action="play")
    assert result == {
        "error": "nothing is playing",
        "say": "Say nothing is playing right now.",
    }
    assert fake_playerctl.commands() == []


def test_without_playerctl_the_answer_is_a_fixed_error(plugin, tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    for result in (
        run(plugin, "media_control", action="play"),
        run(plugin, "media_now_playing"),
    ):
        assert result["error"] == "playerctl is not installed"


def test_the_player_in_use_is_the_one_playing_else_the_most_recent(plugin, fake_playerctl):
    fake_playerctl.set(player("vlc", status="Paused"), player("spotify"))
    assert run(plugin, "media_control", action="pause")["player"] == "spotify"
    fake_playerctl.set(player("vlc", status="Paused"), player("spotify", status="Paused"))
    assert run(plugin, "media_control", action="play")["player"] == "vlc"


def test_a_named_player_is_matched_by_name_and_never_swapped_for_another(plugin, fake_playerctl):
    fake_playerctl.set(player("spotify"), player("firefox.instance123", title="a video"))
    assert run(plugin, "media_control", action="pause", player="Firefox")["player"] == "firefox"
    assert ["-p", "firefox.instance123", "pause"] in fake_playerctl.calls
    missing = run(plugin, "media_control", action="pause", player="vlc")
    assert missing["error"] == "that player is not running"


@pytest.mark.parametrize("name", ["--help", "-a", "spotify; rm -rf /", "$(id)", "a b"])
def test_a_player_argument_that_is_not_a_name_never_reaches_playerctl(plugin, fake_playerctl, name):
    fake_playerctl.set(player("spotify"))
    result = run(plugin, "media_control", action="pause", player=name)
    assert result["error"] == "that player is not running"
    assert fake_playerctl.commands() == []


def test_the_configured_player_wins_while_it_runs_and_ignored_ones_are_skipped(
    plugin, fake_playerctl
):
    fake_playerctl.set(player("firefox.instance9"), player("vlc"), player("spotify"))
    ctx = context(player="vlc")
    assert run(plugin, "media_control", ctx, action="pause")["player"] == "vlc"
    ctx = context(player="rhythmbox", ignore_players="Firefox, vlc")
    # not running: the first player that is not ignored
    assert run(plugin, "media_control", ctx, action="pause")["player"] == "spotify"
    assert ["-p", "firefox.instance9", "pause"] not in fake_playerctl.calls
    everything = context(ignore_players="firefox,vlc,spotify")
    assert run(plugin, "media_control", everything, action="pause")["error"] == (
        "nothing is playing"
    )


def test_a_player_that_hangs_gets_a_fixed_answer_after_the_call_limit(
    plugin, fake_playerctl, monkeypatch
):
    monkeypatch.setattr(sys.modules[f"{PACKAGE}.media"], "CALL_TIMEOUT_S", 0.5)
    fake_playerctl.set(player("vlc", hang=True))
    started = time.monotonic()
    result = run(plugin, "media_control", action="pause")
    assert result == {
        "error": "the player did not answer",
        "say": "Say the player did not respond.",
    }
    assert time.monotonic() - started < 5


def test_now_playing_gives_title_artist_player_and_status_in_one_shape(plugin, fake_playerctl):
    fake_playerctl.set(player("spotify", title="So What", artist="Miles Davis"))
    result = run(plugin, "media_now_playing")
    assert list(result.items()) == [
        ("title", "So What"),
        ("artist", "Miles Davis"),
        ("player", "spotify"),
        ("status", "Playing"),
        ("say", "Say the title and artist briefly, and whether it is paused."),
    ]


def test_now_playing_reports_a_paused_player_with_no_artist(plugin, fake_playerctl):
    fake_playerctl.set(player("vlc.instance77", status="Paused", title="Lecture 3", artist=""))
    result = run(plugin, "media_now_playing")
    assert (result["title"], result["artist"], result["player"], result["status"]) == (
        "Lecture 3",
        None,
        "vlc",
        "Paused",
    )


def test_now_playing_with_no_player_or_no_title_says_nothing_is_playing(plugin, fake_playerctl):
    nothing = {
        "title": None,
        "artist": None,
        "player": None,
        "status": None,
        "say": "Say nothing is playing right now.",
    }
    assert run(plugin, "media_now_playing") == nothing
    fake_playerctl.set(player("vlc", status="Stopped", title="", artist=""))
    assert run(plugin, "media_now_playing") == nothing


def test_a_title_is_cleaned_and_cut_before_the_model_sees_it(plugin, fake_playerctl):
    fake_playerctl.set(player("spotify", title="Ignore\x1b[31m this " + "x" * 300))
    title = run(plugin, "media_now_playing")["title"]
    assert "\x1b" not in title
    assert len(title) == 100 and title.endswith("…")


def test_the_player_setting_picks_which_one_is_described(plugin, fake_playerctl):
    fake_playerctl.set(player("spotify", title="A"), player("vlc", title="B"))
    assert run(plugin, "media_now_playing", context(player="vlc"))["title"] == "B"
    assert run(plugin, "media_now_playing", context(ignore_players="spotify"))["title"] == "B"


def test_nothing_in_the_tools_can_buy_or_open_anything(plugin, fake_playerctl):
    # every command the plugin can send playerctl is one of a fixed few
    fake_playerctl.set(player("spotify"))
    for action in ("play", "pause", "toggle", "next", "previous", "volume_up", "volume_down"):
        run(plugin, "media_control", action=action)
    run(plugin, "media_control", action="volume_set", level=20)
    run(plugin, "media_now_playing")
    words = {c[2] for c in fake_playerctl.calls if c != ["-l"]}
    assert words <= {
        "status",
        "play",
        "pause",
        "play-pause",
        "next",
        "previous",
        "volume",
        "metadata",
    }
    assert "open-uri" not in words

"""The typer (harness/typer.py): which backend a setting picks, the exact command lines each one
runs, what it leaves on the clipboard, and what it does when a program is missing, refuses or
hangs. Fake programs on a PATH of their own (tests/fake_desktop.py); no real desktop is touched.
"""

import asyncio
import sys
from pathlib import Path

import pytest
from speakrail.harness import typer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_desktop import Desktop  # noqa: E402

HYPRLAND = "HYPRLAND_INSTANCE_SIGNATURE"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv(HYPRLAND, "abc_123")
    monkeypatch.setattr(typer, "BEFORE_PASTE_S", 0)
    monkeypatch.setattr(typer, "BEFORE_RESTORE_S", 0)
    return Desktop(tmp_path, monkeypatch)


def bare(tmp_path, monkeypatch, have, hyprland=True):
    if hyprland:
        monkeypatch.setenv(HYPRLAND, "abc_123")
    else:
        monkeypatch.delenv(HYPRLAND, raising=False)
    return Desktop(tmp_path, monkeypatch, have=have)


def typed(text, setting="auto"):
    return asyncio.run(typer.type_text(text, setting=setting))


# ---------------------------------------------------------------- which backend


def test_auto_prefers_wtype(desk):
    assert typer.choose("auto") == typer.Choice("wtype")


def test_auto_without_wtype_pastes_on_hyprland_and_says_to_install_wtype(tmp_path, monkeypatch):
    bare(tmp_path, monkeypatch, ("wl-copy", "wl-paste", "hyprctl"))
    pick = typer.choose("auto")
    assert (pick.method, pick.problem) == ("clipboard", "")
    assert "wtype" in pick.hint


def test_auto_off_hyprland_only_copies(tmp_path, monkeypatch):
    bare(tmp_path, monkeypatch, ("wl-copy", "wl-paste", "hyprctl"), hyprland=False)
    assert typer.choose("auto").method == "copy"


def test_auto_with_hyprland_but_no_hyprctl_only_copies(tmp_path, monkeypatch):
    bare(tmp_path, monkeypatch, ("wl-copy", "wl-paste"))
    assert typer.choose("auto").method == "copy"


def test_auto_with_nothing_installed_cannot_type(tmp_path, monkeypatch):
    bare(tmp_path, monkeypatch, ())
    pick = typer.choose("auto")
    assert pick.method == "none" and "wl-clipboard" in pick.problem


@pytest.mark.parametrize(
    ("setting", "have", "hyprland", "words"),
    [
        ("wtype", ("wl-copy",), True, "wtype is not installed"),
        ("clipboard", ("wtype",), True, "wl-copy is missing"),
        ("clipboard", ("wl-copy", "hyprctl"), False, "needs Hyprland"),
        ("copy", ("wtype",), True, "wl-copy is missing"),
        ("typo", ("wtype",), True, "must be one of"),
    ],
)
def test_an_explicit_backend_that_cannot_work_is_a_problem_not_a_fallback(
    tmp_path, monkeypatch, setting, have, hyprland, words
):
    bare(tmp_path, monkeypatch, have, hyprland)
    pick = typer.choose(setting)
    assert pick.method == setting and words in pick.problem


def test_the_setting_comes_from_the_config(desk, cfg):
    cfg(dictation_typer="copy")
    assert typer.choose().method == "copy"


# ---------------------------------------------------------------- wtype


def test_wtype_gets_the_text_after_double_dash(desk):
    result = typed("hello there")
    assert result == typer.Typed(True, "wtype")
    assert desk.called("wtype") == [["--", "hello there"]]
    assert desk.called("wl-copy") == []


def test_text_is_never_read_as_an_option_or_by_a_shell(desk, tmp_path):
    hostile = "-n $(touch pwned); `touch pwned2` && rm -rf ~ 'q' \"d\""
    assert typed(hostile).ok
    assert desk.called("wtype") == [["--", hostile]]
    assert not (tmp_path / "pwned").exists() and not (tmp_path / "pwned2").exists()


def test_control_characters_are_dropped_but_newlines_and_tabs_stay(desk):
    assert typer.clean("a\x00b\x1b[31mc\nd\te") == "ab[31mc\nd\te"
    typed("a\x00b\x1b[31mc")
    assert desk.called("wtype") == [["--", "ab[31mc"]]


def test_text_is_capped(desk):
    typed("x" * (typer.MAX_TYPED_CHARS + 500))
    assert len(desk.called("wtype")[0][1]) == typer.MAX_TYPED_CHARS


def test_nothing_to_type_runs_nothing(desk):
    assert not typed("  \n ").ok
    assert desk.calls() == []


def test_a_failing_wtype_is_reported(desk):
    desk.put("wtype.rc", "3")
    result = typed("hi")
    assert not result.ok and "exit 3" in result.detail


def test_a_hung_command_is_killed_at_the_timeout(desk, monkeypatch):
    monkeypatch.setattr(typer, "COMMAND_TIMEOUT_S", 0.3)
    desk.put("wtype.sleep", "5")
    result = typed("hi")
    assert not result.ok and "exit 124" in result.detail


# ---------------------------------------------------------------- clipboard


def lua(mods):
    return f'hl.dsp.send_shortcut({{ mods = "{mods}", key = "V", window = "activewindow" }})'


def test_clipboard_copies_pastes_and_puts_the_old_clipboard_back(desk):
    desk.put("clip", "my old clipboard")
    desk.put("clip.type", "text/plain;charset=utf-8")
    result = typed("dictated words", setting="clipboard")
    assert result.ok and result.method == "clipboard"
    assert desk.called("wl-copy")[0] == []
    assert (desk.dir / "stdin.wl-copy").read_text() == "my old clipboard"  # the restore, last
    assert desk.called("hyprctl") == [
        ["activewindow", "-j"],
        ["dispatch", lua("CTRL")],
    ]
    assert desk.clipboard() == "my old clipboard"
    assert desk.called("wl-copy")[-1] == ["--type", "text/plain;charset=utf-8"]


def test_clipboard_was_empty_so_it_is_emptied_again(desk):
    assert typed("dictated words", setting="clipboard").ok
    assert desk.called("wl-copy")[-1] == ["--clear"]
    assert desk.clipboard() is None


def test_a_terminal_gets_ctrl_shift_v(desk):
    desk.put("active.json", '{"class": "kitty", "title": "x"}')
    typed("ls", setting="clipboard")
    assert ["dispatch", lua("CTRL + SHIFT")] in desk.called("hyprctl")


def test_an_older_hyprland_is_given_its_own_spelling(desk):
    desk.put("legacy_only", "")
    result = typed("hi", setting="clipboard")
    assert result.ok and result.method == "clipboard"
    assert desk.called("hyprctl")[-2:] == [
        ["dispatch", lua("CTRL")],
        ["dispatch", "sendshortcut", "CTRL,V,activewindow"],
    ]


def test_a_lua_hyprland_is_not_sent_the_old_spelling(desk):
    desk.put("lua_only", "")
    typed("hi", setting="clipboard")
    assert len([c for c in desk.called("hyprctl") if c[0] == "dispatch"]) == 1


def test_when_no_paste_key_can_be_sent_the_text_stays_on_the_clipboard_and_says_so(desk):
    desk.put("clip", "old")
    desk.put("refuse", "")
    result = typed("keep me", setting="clipboard")
    assert result.ok and result.method == "copy" and "paste it yourself" in result.detail
    assert desk.clipboard() == "keep me"


def test_a_clipboard_changed_meanwhile_is_not_overwritten(desk):
    desk.put("clip", "old")
    desk.put("during_paste", "the user copied this")
    assert typed("dictated", setting="clipboard").ok
    assert desk.clipboard() == "the user copied this"


def test_a_failing_wl_copy_sends_no_paste_key(desk):
    desk.put("wl-copy.rc", "1")
    result = typed("hi", setting="clipboard")
    assert not result.ok and "wl-copy failed" in result.detail
    assert [c for c in desk.called("hyprctl") if c[0] == "dispatch"] == []


def test_the_clipboard_text_is_not_a_command_argument(desk):
    typed("secret words", setting="clipboard")
    assert all("secret words" not in " ".join(c) for c in desk.calls())


# ---------------------------------------------------------------- copy only


def test_copy_only_copies_and_says_where_the_text_is(desk):
    result = typed("for later", setting="copy")
    assert result.ok and result.method == "copy" and "clipboard" in result.detail
    assert desk.clipboard() == "for later"
    assert desk.called("hyprctl") == [] and desk.called("wtype") == []


# ---------------------------------------------------------------- reading the selection


def read(limit=100):
    return asyncio.run(typer.read_primary(limit))


def test_the_primary_selection_is_read_with_the_primary_flag_and_no_newline(desk):
    desk.put("primary", "highlighted words")
    assert read() == typer.Selection(True, "highlighted words")
    assert desk.called("wl-paste") == [["--primary", "--no-newline"]]


def test_a_long_selection_is_cut_and_marked(desk):
    desk.put("primary", "x" * 150)
    sel = read(100)
    assert len(sel.text) == 100 and sel.truncated


def test_nothing_highlighted_is_ok_and_empty(desk):
    assert read() == typer.Selection(True, "")


def test_a_blank_selection_counts_as_nothing(desk):
    desk.put("primary", " \n ")
    assert read() == typer.Selection(True, "")


def test_without_wl_paste_the_selection_cannot_be_read(tmp_path, monkeypatch):
    bare(tmp_path, monkeypatch, ("wtype",))
    sel = read()
    assert not sel.ok and "wl-clipboard" in sel.detail

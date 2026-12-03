"""What each tool does to a vault in a temp folder, and that nothing outside the allowed folders is
read or written, by name, by `..` or through a link."""

import os
import sys

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import load_plugin

from .conftest import FOLDER

BAD_TEXT = {"error": "the text has characters that cannot be saved"}
NOT_ADDED = {"error": "could not add"}
NOT_AVAILABLE = {"error": "the notes folder is not available"}
NO_NOTE = {"error": "no note has that name"}
NOT_EXACT = {"error": "no note has that exact name", "close": []}
MANY = {"error": "more than one note has that name; say which folder or the full name"}
EXISTS = {"error": "a note with that name already exists; add to it instead"}
BAD_NAME = {"error": "that is not a usable note name"}
NO_TEXT = {"error": "there is no text to save"}
NO_QUERY = {"error": "say what to search for"}


def test_make_note_writes_a_titled_file_in_the_inbox(notes, vault):
    n = notes()
    assert n.run("make_note", title="Trip ideas", text="Lisbon in May") == {
        "saved": True,
        "note": "Trip ideas",
    }
    assert (vault / "Assistant" / "Trip ideas.md").read_text(encoding="utf-8") == (
        "# Trip ideas\n\nLisbon in May\n"
    )


def test_make_note_creates_a_missing_inbox_inside_the_allowed_folder(notes, vault):
    n = notes(inbox="Assistant/Inbox")
    assert n.run("make_note", title="a", text="b")["saved"] is True
    assert (vault / "Assistant" / "Inbox" / "a.md").is_file()


def test_make_note_never_replaces_a_note(notes, vault):
    n = notes()
    n.run("make_note", title="Plan", text="first")
    assert n.run("make_note", title="Plan", text="second") == EXISTS
    assert (vault / "Assistant" / "Plan.md").read_text(encoding="utf-8") == "# Plan\n\nfirst\n"


@pytest.mark.parametrize(
    ("title", "filename"),
    [
        ("a/b: c", "a b c.md"),
        ("../../escape", "escape.md"),
        ("  .hidden  ", "hidden.md"),
        ("what? [[link]] #tag", "what link tag.md"),
    ],
)
def test_a_title_becomes_a_plain_file_name_in_the_inbox(notes, vault, title, filename):
    n = notes()
    assert n.run("make_note", title=title, text="x")["saved"] is True
    assert sorted(p.name for p in (vault / "Assistant").iterdir()) == [filename]
    assert not (vault.parent / "escape.md").exists()


@pytest.mark.parametrize("title", ["", "   ", "...", "///"])
def test_a_title_with_nothing_usable_is_refused(notes, vault, title):
    assert notes().run("make_note", title=title, text="x") == BAD_NAME
    assert list((vault / "Assistant").iterdir()) == []


def test_make_note_refuses_empty_and_oversized_text(notes, vault):
    n = notes(write_chars=10)
    assert n.run("make_note", title="a", text="  ") == NO_TEXT
    assert n.run("make_note", title="a", text="x" * 11) == {
        "error": "the text is too long to save; save less at a time"
    }
    assert list((vault / "Assistant").iterdir()) == []


def test_add_to_note_appends_after_a_blank_line(notes, vault):
    n = notes()
    n.run("make_note", title="Log", text="one")
    assert n.run("add_to_note", note="log", text="two") == {"added": True, "note": "Log"}
    assert (vault / "Assistant" / "Log.md").read_text(encoding="utf-8") == "# Log\n\none\n\ntwo\n"


def test_add_to_note_keeps_a_file_that_has_no_final_newline_intact(notes, vault):
    (vault / "Assistant" / "raw.md").write_bytes(b"keep")
    assert notes().run("add_to_note", note="raw", text="more")["added"] is True
    assert (vault / "Assistant" / "raw.md").read_bytes() == b"keep\n\nmore\n"


def test_add_to_note_finds_a_note_in_a_folder_inside_an_allowed_one(notes, vault):
    (vault / "Assistant" / "Deep").mkdir()
    (vault / "Assistant" / "Deep" / "Idea.md").write_text("x\n", encoding="utf-8")
    assert notes().run("add_to_note", note="idea", text="y")["added"] is True
    assert (vault / "Assistant" / "Deep" / "Idea.md").read_text(encoding="utf-8") == "x\n\ny\n"


def test_add_to_note_never_creates_one_and_refuses_empty_text(notes, vault):
    n = notes()
    assert n.run("add_to_note", note="nope", text="y") == NOT_EXACT
    n.run("make_note", title="a", text="b")
    assert n.run("add_to_note", note="a", text="") == NO_TEXT
    assert [p.name for p in (vault / "Assistant").iterdir()] == ["a.md"]


def test_a_note_outside_the_allowed_folders_cannot_be_read_added_to_or_found(notes, vault):
    (vault / "Private" / "diary.md").write_text("secret words\n", encoding="utf-8")
    n = notes()
    assert n.run("read_note", note="diary") == NO_NOTE
    assert n.run("add_to_note", note="diary", text="x") == NOT_EXACT
    assert n.run("search_notes", query="secret") == {"notes": []}
    assert (vault / "Private" / "diary.md").read_text(encoding="utf-8") == "secret words\n"


def test_a_link_to_a_file_outside_the_allowed_folders_is_not_followed(notes, vault):
    (vault / "Private" / "diary.md").write_text("secret words\n", encoding="utf-8")
    (vault / "Assistant" / "link.md").symlink_to(vault / "Private" / "diary.md")
    (vault / "Assistant" / "dir").symlink_to(vault / "Private", target_is_directory=True)
    n = notes()
    assert n.run("read_note", note="link") == NO_NOTE
    assert n.run("read_note", note="diary") == NO_NOTE
    assert n.run("add_to_note", note="link", text="x") == NOT_EXACT
    assert n.run("search_notes", query="secret") == {"notes": []}
    assert (vault / "Private" / "diary.md").read_text(encoding="utf-8") == "secret words\n"


def test_it_will_not_load_with_an_allowed_folder_that_is_a_link(vault):
    (vault / "Linked").symlink_to(vault.parent / "outside", target_is_directory=True)
    (vault / "Alias").symlink_to(vault / "Private", target_is_directory=True)
    for folder in ("Linked", "Alias"):
        with pytest.raises(PluginError):
            load_plugin(FOLDER, config={"vault": str(vault), "allowed": [folder], "inbox": folder})


def test_an_allowed_folder_that_becomes_a_link_out_of_the_vault_is_not_available(notes, vault):
    n = notes(allowed=["Linked"], inbox="Linked")
    (vault / "Linked").symlink_to(vault.parent / "outside", target_is_directory=True)
    assert n.run("make_note", title="a", text="b") == NOT_AVAILABLE
    assert n.run("read_note", note="a") == NOT_AVAILABLE
    assert n.run("search_notes", query="a") == NOT_AVAILABLE
    assert list((vault.parent / "outside").iterdir()) == []


def test_a_vault_that_has_gone_is_not_available(notes, tmp_path):
    n = notes()
    n.ctx.config = {**n.ctx.config, "vault": str(tmp_path / "gone")}
    assert n.run("read_note", note="a") == NOT_AVAILABLE


def test_read_note_gives_the_text_and_whether_it_was_cut(notes, vault):
    (vault / "Assistant" / "Short.md").write_text("hello\n", encoding="utf-8")
    (vault / "Assistant" / "Long.md").write_text("0123456789abcdef", encoding="utf-8")
    n = notes(read_chars=10)
    assert n.run("read_note", note="Short") == {"note": "Short", "text": "hello\n", "cut": False}
    assert n.run("read_note", note="long") == {"note": "Long", "text": "0123456789", "cut": True}


def test_read_note_takes_one_unambiguous_part_of_a_name(notes, vault):
    (vault / "Assistant" / "Garden plan.md").write_text("beans\n", encoding="utf-8")
    (vault / "Assistant" / "Garden shed.md").write_text("tools\n", encoding="utf-8")
    n = notes()
    assert n.run("read_note", note="plan")["note"] == "Garden plan"
    assert n.run("read_note", note="garden") == MANY
    assert n.run("read_note", note="Garden shed")["text"] == "tools\n"
    assert n.run("read_note", note="zzz") == NO_NOTE
    assert n.run("read_note", note="  ") == NO_NOTE


def test_an_exact_name_wins_over_longer_names_that_contain_it(notes, vault):
    (vault / "Assistant" / "Plan.md").write_text("a\n", encoding="utf-8")
    (vault / "Assistant" / "Plan B.md").write_text("b\n", encoding="utf-8")
    assert notes().run("read_note", note="plan")["text"] == "a\n"


def test_hidden_folders_of_the_vault_are_not_searched_when_the_whole_vault_is_allowed(notes, vault):
    (vault / ".obsidian" / "app.md").write_text("needle\n", encoding="utf-8")
    (vault / "Assistant" / "n.md").write_text("needle\n", encoding="utf-8")
    found = notes(allowed=["."]).run("search_notes", query="needle")
    assert [hit["note"] for hit in found["notes"]] == ["n"]


def test_search_finds_names_before_content_and_gives_one_line_of_context(notes, vault):
    (vault / "Assistant" / "Soup.md").write_text(
        "onions\n\nsimmer the soup slowly\n", encoding="utf-8"
    )
    (vault / "Assistant" / "Dinner.md").write_text("tonight: soup\nthen bread\n", encoding="utf-8")
    (vault / "Assistant" / "Other.md").write_text("nothing here\n", encoding="utf-8")
    assert notes().run("search_notes", query="soup") == {
        "notes": [
            {"note": "Soup", "snippet": "simmer the soup slowly"},
            {"note": "Dinner", "snippet": "tonight: soup"},
        ]
    }


def test_search_needs_every_word_and_ignores_case(notes, vault):
    (vault / "Assistant" / "a.md").write_text("Red Apple pie\n", encoding="utf-8")
    (vault / "Assistant" / "b.md").write_text("red wine\n", encoding="utf-8")
    found = notes().run("search_notes", query="APPLE red")
    assert [hit["note"] for hit in found["notes"]] == ["a"]


def test_search_gives_only_the_top_few_and_cuts_the_snippet(notes, vault):
    for i in range(6):
        (vault / "Assistant" / f"n{i}.md").write_text("word " + "y" * 50 + "\n", encoding="utf-8")
    found = notes(search_results=3, snippet_chars=20).run("search_notes", query="word")
    assert [hit["note"] for hit in found["notes"]] == ["n0", "n1", "n2"]
    assert found["notes"][0]["snippet"] == "word yyyyyyyyyyyyyyy"


def test_search_names_the_hit_with_an_empty_snippet_when_only_the_name_matches(notes, vault):
    (vault / "Assistant" / "Budget.md").write_text("numbers\n", encoding="utf-8")
    assert notes().run("search_notes", query="budget") == {
        "notes": [{"note": "Budget", "snippet": ""}]
    }


def test_search_with_no_words_is_refused(notes):
    assert notes().run("search_notes", query="  ") == NO_QUERY


def test_only_markdown_files_are_notes(notes, vault):
    (vault / "Assistant" / "pic.png").write_bytes(b"needle")
    (vault / "Assistant" / "n.txt").write_text("needle", encoding="utf-8")
    assert notes().run("search_notes", query="needle") == {"notes": []}


# ---- fix round 1: hostile text, special files, names


def test_text_with_a_lone_surrogate_is_refused_and_leaves_no_file(notes, vault):
    n = notes()
    assert n.run("make_note", title="surr", text="a\ud800b") == BAD_TEXT
    assert list((vault / "Assistant").iterdir()) == []
    n.run("make_note", title="ok", text="x")
    assert n.run("add_to_note", note="ok", text="a\ud800b") == BAD_TEXT
    assert (vault / "Assistant" / "ok.md").read_text(encoding="utf-8") == "# ok\n\nx\n"


def test_a_title_with_a_lone_surrogate_makes_a_plain_name(notes, vault):
    assert notes().run("make_note", title="a\ud800b", text="x")["saved"] is True
    assert [p.name for p in (vault / "Assistant").iterdir()] == ["ab.md"]


def test_a_fifo_named_like_a_note_never_blocks_and_is_not_a_note(notes, vault):
    os.mkfifo(vault / "Assistant" / "pipe.md")
    n = notes()
    assert n.run("search_notes", query="pipe") == {"notes": []}
    assert n.run("read_note", note="pipe") == NO_NOTE
    assert n.run("add_to_note", note="pipe", text="x") == {
        "error": "no note has that exact name",
        "close": [],
    }
    assert n.run("make_note", title="pipe", text="x") == EXISTS


def test_a_fifo_swapped_in_after_the_lookup_is_refused_by_the_opener_without_blocking(notes, vault):
    notes()  # loads the module
    os.mkfifo(vault / "Assistant" / "pipe.md")
    with pytest.raises(OSError):
        sys.modules["nova_plugins.obsidian.notes"].open_regular(
            vault / "Assistant" / "pipe.md", os.O_RDONLY
        )


def test_an_allowed_folder_that_becomes_a_link_inside_the_vault_is_not_available(notes, vault):
    (vault / "Private" / "secret.md").write_text("s\n", encoding="utf-8")
    n = notes(allowed=["Alias"], inbox="Alias")
    (vault / "Alias").symlink_to(vault / "Private", target_is_directory=True)
    assert n.run("read_note", note="secret") == NOT_AVAILABLE
    assert n.run("make_note", title="a", text="b") == NOT_AVAILABLE


def test_an_inbox_that_is_a_link_is_not_available(notes, vault):
    n = notes(inbox="Assistant/Out")
    (vault / "Assistant" / "Out").symlink_to(vault / "Private", target_is_directory=True)
    assert n.run("make_note", title="a", text="b") == NOT_AVAILABLE
    assert list((vault / "Private").iterdir()) == []


def test_it_will_not_load_with_a_hidden_allowed_or_inbox_folder(vault):
    for config in ({"allowed": [".obsidian"], "inbox": ".obsidian"}, {"inbox": "Assistant/.x"}):
        with pytest.raises(PluginError):
            load_plugin(FOLDER, config={"vault": str(vault), **config})


def test_add_to_note_takes_only_an_exact_name_and_lists_close_ones(notes, vault):
    (vault / "Assistant" / "Garden plan.md").write_text("beans\n", encoding="utf-8")
    (vault / "Assistant" / "Garden shed.md").write_text("tools\n", encoding="utf-8")
    n = notes()
    assert n.run("add_to_note", note="garden", text="x") == {
        "error": "no note has that exact name",
        "close": ["Garden plan", "Garden shed"],
    }
    assert n.run("add_to_note", note="GARDEN PLAN", text="x") == {
        "added": True,
        "note": "Garden plan",
    }
    assert (vault / "Assistant" / "Garden shed.md").read_text(encoding="utf-8") == "tools\n"


def test_with_reading_off_add_to_note_answers_alike_whether_or_not_the_note_exists(notes, vault):
    (vault / "Assistant" / "Real.md").write_text("a\n", encoding="utf-8")
    (vault / "Assistant" / "Real two.md").write_text("a\n", encoding="utf-8")
    n = notes(read_notes=False)
    assert n.run("add_to_note", note="rea", text="x") == NOT_ADDED
    assert n.run("add_to_note", note="missing", text="x") == NOT_ADDED
    assert n.run("add_to_note", note="Real", text="x") == {"added": True, "note": "Real"}


def test_make_note_refuses_a_name_that_differs_only_in_case_or_form(notes, vault):
    n = notes()
    n.run("make_note", title="Trip", text="a")
    assert n.run("make_note", title="trip", text="b") == EXISTS
    n.run("make_note", title="Cafe\u0301", text="a")
    assert n.run("make_note", title="Caf\u00e9", text="b") == EXISTS


def test_names_are_normalised_so_a_composed_lookup_finds_a_decomposed_title(notes, vault):
    n = notes()
    n.run("make_note", title="Cafe\u0301 list", text="milk")
    assert [p.name for p in (vault / "Assistant").iterdir()] == ["Caf\u00e9 list.md"]
    assert n.run("read_note", note="Caf\u00e9 list")["text"] == "# Café list\n\nmilk\n"


def test_a_long_title_is_cut_by_bytes_so_the_file_system_takes_it(notes, vault):
    assert notes().run("make_note", title="日" * 100, text="x")["saved"] is True
    (name,) = [p.name for p in (vault / "Assistant").iterdir()]
    assert len(name.encode()) <= 203


@pytest.mark.parametrize(
    ("title", "filename"),
    [("a\u202eb", "ab.md"), ("a\x7fb", "ab.md"), ("a\u2028b", "ab.md")],
)
def test_bidi_and_control_characters_are_dropped_from_a_name(notes, vault, title, filename):
    assert notes().run("make_note", title=title, text="x")["saved"] is True
    assert [p.name for p in (vault / "Assistant").iterdir()] == [filename]


@pytest.mark.parametrize("title", ["CON", "nul", "Com1", "lpt9.txt", "aux."])
def test_windows_reserved_names_are_refused(notes, vault, title):
    assert notes().run("make_note", title=title, text="x") == BAD_NAME


def test_add_to_note_stops_at_the_note_size_cap(notes, vault):
    (vault / "Assistant" / "big.md").write_bytes(b"x" * (1_000_000 - 5))
    n = notes()
    assert n.run("add_to_note", note="big", text="y" * 10) == {
        "error": "that note is too long to add to"
    }
    assert (vault / "Assistant" / "big.md").stat().st_size == 1_000_000 - 5


def test_search_does_not_enter_hidden_folders_and_reads_a_prefix_only(notes, vault):
    (vault / "Assistant" / ".git").mkdir()
    (vault / "Assistant" / ".git" / "x.md").write_text("needle\n", encoding="utf-8")
    (vault / "Assistant" / "late.md").write_text("a" * 25_000 + " needle\n", encoding="utf-8")
    assert notes().run("search_notes", query="needle") == {"notes": []}


def test_search_looks_at_no_more_folders_than_the_cap(notes, vault, monkeypatch):
    import sys

    n = notes(search_results=10)  # loading imports the module afresh: patch after it
    monkeypatch.setattr(sys.modules["nova_plugins.obsidian.notes"], "MAX_SCAN_DIRS", 3)
    for i in range(6):
        (vault / "Assistant" / f"d{i}").mkdir()
        (vault / "Assistant" / f"d{i}" / "n.md").write_text("needle\n", encoding="utf-8")
    # the allowed folder itself is the first of the three
    assert len(n.run("search_notes", query="needle")["notes"]) == 2

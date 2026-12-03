"""Notes in a vault, a folder of Markdown files. Every path a tool touches is resolved first and
must lie inside one of the allowed folders, which must themselves lie inside the vault: a name, a
`..` or a link cannot lead out. Only regular files are notes. Nothing here deletes, renames or
moves a file."""

from __future__ import annotations

import os
import re
import stat
import unicodedata
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePath

# A search or a name lookup looks at this many notes and this many folders and no more, so a huge
# vault cannot hold a tool call; the tools' time limit is the second guard.
MAX_SCAN_FILES = 2000
MAX_SCAN_DIRS = 500
# How much of one note a search reads: enough for the top of a note, and a search keeps only a
# snippet of each, so its memory does not grow with the vault.
SEARCH_READ_CHARS = 20_000
# A file name longer than this many bytes is cut: file systems refuse names near 255 bytes, and
# the model would not say a title that long. Bytes, not characters: a CJK character is three.
MAX_NAME_BYTES = 200
# add_to_note refuses to grow a note past this: the write size cap is per call, and calls repeat.
MAX_NOTE_BYTES = 1_000_000
# How many close names add_to_note offers when no note has the exact name.
MAX_CLOSE = 5
# Characters a file name cannot or should not hold: path separators, and what Obsidian reads as
# link syntax (`#`, `^`, `[`, `]`, `|`) or Windows refuses (`:*?"<>`), so the vault also syncs.
UNUSABLE_IN_NAME = re.compile(r'[\\/:*?"<>|#^\[\]]')
# Unicode categories dropped from a name: controls, format characters (bidi overrides), line and
# paragraph separators, and lone surrogates.
DROPPED_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp"}
# Names Windows will not create, with or without an extension.
WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)

NOT_AVAILABLE = {"error": "the notes folder is not available"}
NO_NOTE = {"error": "no note has that name"}
MANY = {"error": "more than one note has that name; say which folder or the full name"}
EXISTS = {"error": "a note with that name already exists; add to it instead"}
BAD_NAME = {"error": "that is not a usable note name"}
NO_TEXT = {"error": "there is no text to save"}
BAD_TEXT = {"error": "the text has characters that cannot be saved"}
TOO_LONG = {"error": "the text is too long to save; save less at a time"}
NOTE_FULL = {"error": "that note is too long to add to"}
NO_QUERY = {"error": "say what to search for"}
NOT_READ = {"error": "the note could not be read"}
NOT_SAVED = {"error": "the note could not be saved"}
# With reading off, a guest must not learn from the answer whether a note exists.
NOT_ADDED = {"error": "could not add"}

NOTE_SPECS = {
    "make_note": {
        "domain": "notes",
        "mode": "sync",
        "args": {"title": "string", "text": "string"},
        "arg_descriptions": {
            "title": "a short name for the note, e.g. Trip ideas",
            "text": "what the note says, in the user's words",
        },
        "returns": "{saved, note}",
        "description": "Save a new note in the user's notes (Obsidian): 'make a note that...', "
        "'write that down in my notes', ideas and longer text to keep. Not for to-do or shopping "
        "lists or reminders: the house tools handle those. Use it, not record_note, for a note "
        "that should be kept: record_note forgets at the end of the conversation. It never "
        "replaces a note; to add to one that exists use add_to_note.",
    },
    "add_to_note": {
        "domain": "notes",
        "mode": "sync",
        "args": {"note": "string", "text": "string"},
        "arg_descriptions": {
            "note": "the exact name of an existing note, e.g. Trip ideas",
            "text": "what to add at the end, in the user's words",
        },
        "returns": "{added, note}",
        "description": "Add text at the end of an existing note of the user's: 'add to my trip "
        "ideas note that...'. It needs the note's exact name; when none has it the error lists "
        "close names, so ask the user which. Not for to-do or shopping lists or reminders: the "
        "house tools handle those. It does not create a note; use make_note for that.",
    },
    "read_note": {
        "domain": "notes",
        "mode": "sync",
        "args": {"note": "string"},
        "arg_descriptions": {"note": "the name of the note, e.g. Trip ideas"},
        "returns": "{note, text, cut}",
        "description": "Read one of the user's notes: 'what's in my trip ideas note'. If cut is "
        "true the note is longer than the text given: summarise what you have in a sentence or "
        "two, do not read it out. For a to-do or shopping list use the house tools.",
    },
    "search_notes": {
        "domain": "notes",
        "mode": "sync",
        "args": {"query": "string"},
        "arg_descriptions": {"query": "the words to look for in note names and in the notes"},
        "returns": "{notes: [{note, snippet}]}",
        "description": "Search the user's notes by name and content: 'search my notes for "
        "soup', 'which note mentions the boiler'. Gives the best few, with a line of each.",
    },
}


def _fold(text: str) -> str:
    """Composed and case-folded, so that a name typed either way compares equal."""
    return unicodedata.normalize("NFC", text).casefold()


def _norm(name: str) -> str:
    """A name as compared: folded, one space between words."""
    return " ".join(_fold(name).split())


def inside_vault(folder: str) -> bool:
    """A folder setting that stays under the vault by its words: relative, no `..`, no `~`, no
    hidden component (Obsidian's own settings, `.git`: notes there are never read)."""
    path = PurePath(folder)
    return (
        not path.is_absolute()
        and not folder.startswith("~")
        and not any(part == ".." or part.startswith(".") for part in path.parts)
    )


def within(folder: str, parent: str) -> bool:
    """`folder` is `parent` or inside it, by their words."""
    if not (inside_vault(folder) and inside_vault(parent)):
        return False
    return PurePath(folder).parts[: len(PurePath(parent).parts)] == PurePath(parent).parts


def vault_exists(config: Mapping) -> bool:
    return _vault(config) is not None


def _vault(config: Mapping) -> Path | None:
    vault = Path(str(config["vault"])).expanduser().resolve()
    return vault if vault.is_dir() else None


def folder_is_plain(config: Mapping, folder: str) -> bool:
    """`folder` stays under the vault by its words and no part of it that exists is a link, so a
    link inside the vault cannot stand in for an allowed folder. A folder not made yet is fine
    (the inbox is made when the first note goes in)."""
    vault = _vault(config)
    if vault is None or not inside_vault(folder):
        return False
    here = vault
    for part in PurePath(folder).parts:
        here = here / part
        if here.is_symlink():
            return False
    return True


def _roots(config: Mapping) -> list[Path]:
    """The allowed folders that exist and are plain folders of the vault."""
    vault = _vault(config)
    if vault is None:
        return []
    return [
        vault / folder
        for folder in config["allowed"]
        if folder_is_plain(config, folder) and (vault / folder).is_dir()
    ]


def open_regular(path: Path, flags: int, mode: int = 0o644) -> int:
    """A file descriptor for a regular file that is not a link. Never blocks on a pipe or a
    device (O_NONBLOCK), never follows a link (O_NOFOLLOW), and refuses what is not a regular
    file after opening it, so a swap since the lookup changes nothing."""
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _notes(roots: list[Path]) -> Iterator[Path]:
    """The regular Markdown files under the roots, in name order. Links are neither entered nor
    notes, and hidden folders and files are skipped and never listed."""
    files = dirs = 0
    for root in roots:
        for here, folders, names in os.walk(root, followlinks=False):
            dirs += 1
            if dirs > MAX_SCAN_DIRS:
                return
            folders[:] = sorted(f for f in folders if not f.startswith("."))
            for file in sorted(names):
                if file.startswith(".") or not file.endswith(".md"):
                    continue
                path = Path(here) / file
                try:
                    if not stat.S_ISREG(os.lstat(path).st_mode):
                        continue
                except OSError:
                    continue
                files += 1
                if files > MAX_SCAN_FILES:
                    return
                yield path


def _find(roots: list[Path], note: str, *, exact_only: bool = False) -> Path | dict:
    """The one note called `note`: the whole name first, then (unless `exact_only`) a name that
    contains it. A dict is the refusal; with `exact_only` it lists the close names."""
    wanted = _norm(note.removesuffix(".md"))
    if not wanted:
        return NO_NOTE
    exact, partial = [], []
    for path in _notes(roots):
        stem = _norm(path.stem)
        if stem == wanted:
            exact.append(path)
        elif wanted in stem:
            partial.append(path)
    if exact_only:
        if not exact:
            return {
                "error": "no note has that exact name",
                "close": [p.stem for p in partial[:MAX_CLOSE]],
            }
        return exact[0] if len(exact) == 1 else MANY
    found = exact or partial
    if not found:
        return NO_NOTE
    return found[0] if len(found) == 1 else MANY


def _read_start(path: Path, chars: int) -> str:
    with os.fdopen(open_regular(path, os.O_RDONLY), encoding="utf-8", errors="replace") as handle:
        return handle.read(chars)


def _file_name(title: str) -> str:
    """A plain file name from a title, or "" when nothing usable is left."""
    name = unicodedata.normalize("NFC", str(title))
    name = "".join(c for c in name if unicodedata.category(c) not in DROPPED_CATEGORIES)
    name = " ".join(UNUSABLE_IN_NAME.sub(" ", name).split())
    while len(name.encode("utf-8")) > MAX_NAME_BYTES:
        name = name[:-1]
    name = name.strip(". ")
    return "" if WINDOWS_RESERVED.match(name) else name


def make_note(config: Mapping, title: str, text: str) -> dict:
    name = _file_name(title)
    if not name:
        return BAD_NAME
    body = str(text).strip()
    if not body:
        return NO_TEXT
    if len(body) > config["write_chars"]:
        return TOO_LONG
    # Encoded before the file is made: a lone surrogate must not leave an empty note behind.
    try:
        data = f"# {name}\n\n{body}\n".encode()
    except UnicodeEncodeError:
        return BAD_TEXT
    vault, roots = _vault(config), _roots(config)
    if vault is None or not folder_is_plain(config, config["inbox"]):
        return NOT_AVAILABLE
    inbox = vault / config["inbox"]
    if not any(inbox.is_relative_to(root) for root in roots):
        return NOT_AVAILABLE
    wanted = _norm(name)
    if any(_norm(path.stem) == wanted for path in _notes(roots)):
        return EXISTS
    target = inbox / f"{name}.md"
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        fd = open_regular(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        return EXISTS
    except OSError:
        return NOT_SAVED
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError:
        # A half-written note would hold the name and say nothing.
        target.unlink(missing_ok=True)
        return NOT_SAVED
    return {"saved": True, "note": name}


def add_to_note(config: Mapping, note: str, text: str) -> dict:
    body = str(text).strip()
    if not body:
        return NO_TEXT
    if len(body) > config["write_chars"]:
        return TOO_LONG
    try:
        added = body.encode()
    except UnicodeEncodeError:
        return BAD_TEXT
    roots = _roots(config)
    if not roots:
        return NOT_AVAILABLE
    path = _find(roots, str(note), exact_only=True)
    if isinstance(path, dict):
        return path if config["read_notes"] else NOT_ADDED
    try:
        fd = open_regular(path, os.O_RDWR | os.O_APPEND)
    except OSError:
        return NOT_SAVED
    try:
        with os.fdopen(fd, "r+b") as handle:
            size = os.fstat(fd).st_size
            if size + len(added) + 2 > MAX_NOTE_BYTES:
                return NOTE_FULL
            last = os.pread(fd, 1, size - 1) if size else b""
            # One blank line between the old text and the new, whether or not the file ends in one.
            gap = b"" if size == 0 else b"\n" if last == b"\n" else b"\n\n"
            handle.write(gap + added + b"\n")
    except OSError:
        return NOT_SAVED
    return {"added": True, "note": path.stem}


def read_note(config: Mapping, note: str) -> dict:
    roots = _roots(config)
    if not roots:
        return NOT_AVAILABLE
    path = _find(roots, str(note))
    if isinstance(path, dict):
        return path
    limit = config["read_chars"]
    try:
        text = _read_start(path, limit + 1)
    except OSError:
        return NOT_READ
    return {"note": path.stem, "text": text[:limit], "cut": len(text) > limit}


def search_notes(config: Mapping, query: str) -> dict:
    terms = _norm(str(query)).split()
    if not terms:
        return NO_QUERY
    roots = _roots(config)
    if not roots:
        return NOT_AVAILABLE
    hits = []
    for path in _notes(roots):
        try:
            text = _read_start(path, SEARCH_READ_CHARS)
        except OSError:
            continue
        name, body = _norm(path.stem), _fold(text)
        if not all(term in name or term in body for term in terms):
            continue
        by_name = all(term in name for term in terms)
        count = sum(body.count(term) for term in terms)
        line = next(
            (ln.strip() for ln in text.splitlines() if any(t in _fold(ln) for t in terms)), ""
        )
        hits.append((not by_name, -count, path, line[: config["snippet_chars"]]))
    hits.sort(key=lambda hit: hit[:3])
    top = hits[: config["search_results"]]
    return {"notes": [{"note": path.stem, "snippet": line} for _, _, path, line in top]}

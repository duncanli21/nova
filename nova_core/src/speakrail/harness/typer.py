"""Putting text into the focused desktop window, and reading what is highlighted there.

Used by dictation and the selection tools (dictation.py, selection.py), and by nothing else.
Wayland only: `wtype` types, `wl-copy` and `wl-paste` reach the clipboard and the primary
selection, and on Hyprland `hyprctl` sends the paste shortcut.

Every command is an argument list (no shell) with a timeout. Text is never part of a command's
name or flags: it follows `--`, or goes in on the command's standard input.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass

from ..config import CFG, DICTATION_TYPERS, child_env, on_hyprland

# The most text one insertion carries: a dictated or rewritten passage, never a book.
MAX_TYPED_CHARS = 20_000
COMMAND_TIMEOUT_S = 3.0
# A paste works when the application has read the clipboard: wait before the shortcut, and
# again before the old clipboard goes back.
BEFORE_PASTE_S = 0.08
BEFORE_RESTORE_S = 0.6
# The most of an earlier clipboard that is kept to put back.
MAX_SAVED_CLIPBOARD = 8 * 1024 * 1024
# Terminals paste with Ctrl+Shift+V; Ctrl+V means something else there.
TERMINAL_CLASSES = frozenset(
    {
        "alacritty",
        "com.mitchellh.ghostty",
        "contour",
        "foot",
        "footclient",
        "ghostty",
        "gnome-terminal-server",
        "kitty",
        "konsole",
        "org.gnome.console",
        "org.gnome.terminal",
        "org.kde.konsole",
        "org.wezfurlong.wezterm",
        "rio",
        "st",
        "st-256color",
        "terminator",
        "tilix",
        "urxvt",
        "wezterm",
        "xterm",
        "xterm-256color",
    }
)
WTYPE_HINT = "install wtype (pacman -S wtype) so text can be typed into any window"
CLIPBOARD_HINT = "install wl-clipboard (pacman -S wl-clipboard)"


@dataclass(frozen=True)
class Typed:
    """What an insertion did. `detail` is plain words fit to read out or show."""

    ok: bool
    method: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Choice:
    """The backend a setting resolves to; `problem` is why it cannot be used, "" when it can."""

    method: str
    problem: str = ""
    hint: str = ""


@dataclass(frozen=True)
class Selection:
    """What is highlighted. `ok` is False only when it could not be read at all; nothing
    highlighted is ok with empty text."""

    ok: bool
    text: str = ""
    truncated: bool = False
    detail: str = ""


def choose(setting: str | None = None, *, which: Callable = shutil.which) -> Choice:
    """The backend for a `typer` setting. `auto` picks wtype, else clipboard on Hyprland, else
    copy. An explicit backend that cannot work comes back with a `problem` (the caller refuses:
    the user named it); `hint` is advice for a better setup that still works."""
    setting = (CFG.dictation_typer if setting is None else setting).strip().lower() or "auto"
    if setting not in DICTATION_TYPERS:
        return Choice(setting, f"typer must be one of {', '.join(DICTATION_TYPERS)}")
    hypr = on_hyprland()
    have = {name: which(name) is not None for name in ("wtype", "wl-copy", "wl-paste", "hyprctl")}
    if setting == "auto":
        if have["wtype"]:
            return Choice("wtype")
        if have["wl-copy"] and hypr and have["hyprctl"]:
            return Choice("clipboard", hint=WTYPE_HINT)
        if have["wl-copy"]:
            return Choice("copy", hint=WTYPE_HINT)
        return Choice("none", f"nothing here can type: {WTYPE_HINT}, or {CLIPBOARD_HINT}")
    if setting == "wtype" and not have["wtype"]:
        return Choice(setting, f"typer = wtype, but wtype is not installed: {WTYPE_HINT}")
    if setting in ("clipboard", "copy") and not have["wl-copy"]:
        return Choice(setting, f"typer = {setting}, but wl-copy is missing: {CLIPBOARD_HINT}")
    if setting == "clipboard" and not (hypr and have["hyprctl"]):
        return Choice(
            setting, "typer = clipboard needs Hyprland (hyprctl) to send the paste shortcut"
        )
    return Choice(setting)


async def run(
    argv: list[str],
    *,
    stdin: bytes | None = None,
    capture: bool = True,
    timeout: float = COMMAND_TIMEOUT_S,
) -> tuple[int, bytes]:
    """Run one command: (exit code, its standard output); 127 when it is missing, 124 on a
    timeout (the process is killed). `capture=False` leaves the output unread: wl-copy forks a
    server that holds its output open for as long as the clipboard is Nova's."""
    path = shutil.which(argv[0])
    if path is None:
        return 127, b""
    sink = asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL
    try:
        proc = await asyncio.create_subprocess_exec(
            path,
            *argv[1:],
            env=child_env(),  # ours without any secret: the session's own variables are needed
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=sink,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return 127, b""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, b""
    return proc.returncode or 0, out or b""


def clean(text: str) -> str:
    """The text as it will be typed: no NUL or other control character that is not a newline or
    a tab, and no more than MAX_TYPED_CHARS."""
    kept = "".join(c for c in text if c in "\n\t" or c.isprintable())
    return kept[:MAX_TYPED_CHARS]


async def type_text(text: str, *, setting: str | None = None) -> Typed:
    """Insert `text` at the cursor of the focused window, replacing a highlight where the
    application does (typing over a selection does, in every toolkit that matters)."""
    text = clean(text)
    if not text.strip():
        return Typed(False, "", "there was nothing to type")
    pick = choose(setting)
    if pick.problem:
        return Typed(False, pick.method, pick.problem)
    if pick.method == "wtype":
        code, _ = await run(["wtype", "--", text], capture=False)
        if code != 0:
            return Typed(False, "wtype", f"wtype failed (exit {code})")
        return Typed(True, "wtype")
    if pick.method == "copy":
        code, _ = await run(["wl-copy"], stdin=text.encode(), capture=False)
        if code != 0:
            return Typed(False, "copy", f"wl-copy failed (exit {code})")
        return Typed(True, "copy", "It is on the clipboard: paste it where you want it.")
    return await _paste(text, pick.hint)


async def _clipboard() -> tuple[str, bytes] | None:
    """The clipboard as (mime type, bytes), None when it is empty or too big to keep."""
    if shutil.which("wl-paste") is None:
        return None
    code, listing = await run(["wl-paste", "--list-types"])
    types = listing.decode(errors="replace").split() if code == 0 else []
    if not types:
        return None
    mime = next((t for t in types if t.startswith("text/plain")), types[0])
    code, data = await run(["wl-paste", "--no-newline", "--type", mime])
    if code != 0 or len(data) > MAX_SAVED_CLIPBOARD:
        return None
    return mime, data


async def _paste_keys() -> list[list[str]]:
    """The hyprctl commands that send the paste shortcut, the Lua config's spelling first and
    the older one second (a command of the wrong kind is refused and sends nothing)."""
    mods = "CTRL"
    code, out = await run(["hyprctl", "activewindow", "-j"])
    if code == 0:
        try:
            window = json.loads(out)
            cls = str(window.get("class") or window.get("initialClass") or "").lower()
        except (ValueError, AttributeError):
            cls = ""
        if cls in TERMINAL_CLASSES:
            mods = "CTRL SHIFT"
    lua_mods = mods.replace(" ", " + ")
    lua = f'hl.dsp.send_shortcut({{ mods = "{lua_mods}", key = "V", window = "activewindow" }})'
    return [
        ["hyprctl", "dispatch", lua],
        ["hyprctl", "dispatch", "sendshortcut", f"{mods},V,activewindow"],
    ]


async def _paste(text: str, note: str) -> Typed:
    saved = await _clipboard()
    code, _ = await run(["wl-copy"], stdin=text.encode(), capture=False)
    if code != 0:
        return Typed(False, "clipboard", f"wl-copy failed (exit {code})")
    await asyncio.sleep(BEFORE_PASTE_S)
    sent = False
    for argv in await _paste_keys():
        code, out = await run(argv)
        if code == 0 and out.strip().lower().startswith(b"ok"):
            sent = True
            break
    if not sent:
        return Typed(
            True,
            "copy",
            "I could not send the paste key, so the text is on the clipboard: paste it yourself.",
        )
    await asyncio.sleep(BEFORE_RESTORE_S)
    await _restore(text, saved)
    return Typed(True, "clipboard", note)


async def _restore(text: str, saved: tuple[str, bytes] | None) -> None:
    """Put the clipboard back as it was, unless the user copied something else meanwhile."""
    code, now = await run(["wl-paste", "--no-newline"])
    if code == 0 and now.decode(errors="replace") != text:
        return
    if saved is None:
        await run(["wl-copy", "--clear"], capture=False)
    else:
        mime, data = saved
        await run(["wl-copy", "--type", mime], stdin=data, capture=False)


async def read_primary(limit: int) -> Selection:
    """The highlighted text (the primary selection), cut to `limit` characters."""
    if shutil.which("wl-paste") is None:
        return Selection(False, detail=f"I cannot read the selection: {CLIPBOARD_HINT}")
    code, out = await run(["wl-paste", "--primary", "--no-newline"])
    if code in (124, 127):
        return Selection(False, detail="I could not read the selection just now.")
    if (
        code != 0
    ):  # wl-paste says "Nothing is copied" with a failing exit when nothing is highlighted
        return Selection(True)
    text = out.decode(errors="replace")
    if not text.strip():
        return Selection(True)
    return Selection(True, text[:limit], len(text) > limit)

"""Fake wtype, wl-copy, wl-paste and hyprctl on a PATH of their own, for the typer's tests.

The fakes keep a clipboard and a primary selection as files and log every call, so a test reads
what a command line was and what the clipboard holds afterwards, as the real programs would
leave it. Nothing here touches the real desktop: PATH holds only this folder.
"""

from __future__ import annotations

import shutil
import stat
from pathlib import Path

LOG_LINE = """{
  printf '%s' "$NAME"
  for a in "$@"; do printf '\\t%s' "$a"; done
  printf '\\n'
} >> "$FAKE_DIR/calls.log"
"""

SCRIPTS = {
    "wtype": """cat > /dev/null
[ -f "$FAKE_DIR/wtype.sleep" ] && sleep "$(cat "$FAKE_DIR/wtype.sleep")"
exit "$(cat "$FAKE_DIR/wtype.rc" 2>/dev/null || echo 0)"
""",
    "wl-copy": """cat > "$FAKE_DIR/stdin.wl-copy"
if [ "$1" = "--clear" ]; then rm -f "$FAKE_DIR/clip" "$FAKE_DIR/clip.type"
else cp "$FAKE_DIR/stdin.wl-copy" "$FAKE_DIR/clip"
  kind=text/plain
  [ "$1" = "--type" ] && kind=$2
  echo "$kind" > "$FAKE_DIR/clip.type"
fi
exit "$(cat "$FAKE_DIR/wl-copy.rc" 2>/dev/null || echo 0)"
""",
    "wl-paste": """case "$1" in
  --list-types) [ -f "$FAKE_DIR/clip" ] || { echo "Nothing is copied" >&2; exit 1; }
    cat "$FAKE_DIR/clip.type" ;;
  --primary) [ -f "$FAKE_DIR/primary" ] || { echo "Nothing is copied" >&2; exit 1; }
    cat "$FAKE_DIR/primary" ;;
  *) [ -f "$FAKE_DIR/clip" ] || { echo "Nothing is copied" >&2; exit 1; }
    cat "$FAKE_DIR/clip" ;;
esac
""",
    "hyprctl": """case "$1" in
  activewindow) cat "$FAKE_DIR/active.json" 2>/dev/null || echo '{"class": "firefox"}' ;;
  dispatch)
    [ -f "$FAKE_DIR/during_paste" ] && cp "$FAKE_DIR/during_paste" "$FAKE_DIR/clip"
    case "$2" in
      hl.*) [ -f "$FAKE_DIR/legacy_only" ] && { echo "error: not lua"; exit 0; } ;;
      *) [ -f "$FAKE_DIR/lua_only" ] && { echo "unknown dispatcher"; exit 0; } ;;
    esac
    [ -f "$FAKE_DIR/refuse" ] && { echo "error: no window"; exit 0; }
    echo ok ;;
esac
""",
}
TOOLS = ("sh", "cat", "sleep", "cp", "rm")


class Desktop:
    def __init__(self, root: Path, monkeypatch, have=("wtype", "wl-copy", "wl-paste", "hyprctl")):
        self.dir = root / "fake"
        self.bin = root / "bin"
        self.dir.mkdir()
        self.bin.mkdir()
        for tool in TOOLS:
            shutil.copy(shutil.which(tool), self.bin / tool)
        for name in have:
            self.install(name)
        monkeypatch.setenv("PATH", str(self.bin))
        monkeypatch.setenv("FAKE_DIR", str(self.dir))

    def install(self, name: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\nNAME={name}\n{LOG_LINE}{SCRIPTS[name]}")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def put(self, name: str, text: str) -> None:
        (self.dir / name).write_text(text)

    def clipboard(self) -> str | None:
        path = self.dir / "clip"
        return path.read_text() if path.exists() else None

    def calls(self) -> list[list[str]]:
        path = self.dir / "calls.log"
        return [line.split("\t") for line in path.read_text().splitlines()] if path.exists() else []

    def called(self, name: str) -> list[list[str]]:
        return [c[1:] for c in self.calls() if c[0] == name]

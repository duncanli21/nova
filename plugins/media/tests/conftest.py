"""Shared by the media tests: a fake `playerctl` program on a temporary PATH, so no real player
(or message bus) is needed, and the plugin loaded the way core loads it.

`fake_playerctl` returns a `Fake`: call `fake.set(player(...), ...)`, dicts with `name`, `status`,
`title`, `artist`, `volume` (0.0-1.0), and optionally `novolume` / `hang`; read what ran in
`fake.calls` (one list of arguments per run)."""

import json
import stat
import sys
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
PACKAGE = "nova_plugins.media"

SCRIPT = f"""#!{sys.executable}
import json, os, sys, time
state_path = os.environ["FAKE_PLAYERCTL_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
with open(state_path + ".calls", "a") as log:
    log.write(json.dumps(args) + "\\n")
players = state["players"]
if args == ["-l"]:
    if not players:
        print("No players found", file=sys.stderr)
        sys.exit(1)
    print("\\n".join(p["name"] for p in players))
    sys.exit(0)
if args[0] != "-p":
    sys.exit(2)
found = [p for p in players if p["name"] == args[1]]
if not found:
    print("Could not connect to player", file=sys.stderr)
    sys.exit(1)
player, command, rest = found[0], args[2], args[3:]
if player.get("hang"):
    time.sleep(30)
if command == "status":
    print(player["status"])
elif command in ("play", "pause", "play-pause", "next", "previous"):
    if command == "play-pause":
        player["status"] = "Paused" if player["status"] == "Playing" else "Playing"
    elif command in ("play", "pause"):
        player["status"] = "Playing" if command == "play" else "Paused"
elif command == "metadata":
    if not player.get(rest[0]):
        sys.exit(1)
    print(player[rest[0]])
elif command == "volume":
    if player.get("novolume"):
        sys.exit(1)
    if rest:
        text = rest[0]
        if text[-1] in "+-":
            delta = float(text[:-1]) * (1 if text[-1] == "+" else -1)
            player["volume"] = min(1.0, max(0.0, player["volume"] + delta))
        else:
            player["volume"] = float(text)
    else:
        print("%f" % player["volume"])
json.dump(state, open(state_path, "w"))
"""


def player(name, status="Playing", title="Blue Train", artist="John Coltrane", volume=0.5, **more):
    return {
        "name": name,
        "status": status,
        "title": title,
        "artist": artist,
        "volume": volume,
        **more,
    }


class Fake:
    def __init__(self, folder: Path):
        self.folder = folder
        self.state = folder / "state.json"
        self.players: list[dict] = []

    def save(self):
        self.state.write_text(json.dumps({"players": self.players}), encoding="utf-8")

    def set(self, *players: dict):
        self.players = list(players)
        self.save()

    @property
    def calls(self) -> list[list[str]]:
        path = Path(str(self.state) + ".calls")
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def commands(self) -> list[list[str]]:
        """The calls that were not a lookup (`-l`, status, metadata, a plain volume read)."""
        return [
            c
            for c in self.calls
            if c != ["-l"] and c[2:3] not in (["status"], ["metadata"]) and c[2:] != ["volume"]
        ]

    def player(self, name) -> dict:
        saved = json.loads(self.state.read_text(encoding="utf-8"))["players"]
        return next(p for p in saved if p["name"] == name)


@pytest.fixture
def fake_playerctl(tmp_path, monkeypatch):
    """A `playerctl` on PATH that is the fake; PATH is only that folder plus the system's."""
    folder = tmp_path / "fake"
    folder.mkdir()
    script = folder / "playerctl"
    script.write_text(SCRIPT, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    fake = Fake(folder)
    fake.save()
    monkeypatch.setenv("FAKE_PLAYERCTL_STATE", str(fake.state))
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    # real players or a real playerctl further along PATH must never be reached
    return fake


@pytest.fixture
def plugin(fake_playerctl):
    # load_plugin runs the load-time playerctl check, so the fake must be on PATH first.
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]
    return load_plugin(FOLDER)


def context(**config):
    return FakeContext.for_plugin(FOLDER, config=config)

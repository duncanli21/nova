"""The playerctl work and the answers for the media plugin. `playerctl` is started without a
shell, with a time limit; every answer the model sees is a fixed phrase or a short, cleaned title
and artist (a player's own text is untrusted)."""

from __future__ import annotations

import asyncio
import re
import shutil

from speakrail.plugin_api import child_env

PROGRAM = "playerctl"
# One playerctl call. A player that hangs on the message bus must not hold a turn.
CALL_TIMEOUT_S = 2.0
# What a title or an artist is cut to; a longer one is read aloud badly anyway.
TEXT_MAX_CHARS = 100
# A player name as `playerctl -l` writes it ("spotify", "firefox.instance1234"). Anything else,
# above all a leading "-", could be taken for an option, so it is refused.
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")

ACTIONS = ("play", "pause", "toggle", "next", "previous", "volume_up", "volume_down", "volume_set")
# What the model may say for an action it half remembers -> the action.
ALIASES = {
    "resume": "play",
    "unpause": "play",
    "play_pause": "toggle",
    "skip": "next",
    "next_track": "next",
    "prev": "previous",
    "back": "previous",
    "previous_track": "previous",
    "louder": "volume_up",
    "quieter": "volume_down",
    "softer": "volume_down",
    "volume": "volume_set",
    "set_volume": "volume_set",
}
# The playerctl command word for each action that is not a volume change.
COMMANDS = {
    "play": "play",
    "pause": "pause",
    "toggle": "play-pause",
    "next": "next",
    "previous": "previous",
}

NO_PLAYERCTL = {
    "error": "playerctl is not installed",
    "say": "Say the media control needs the playerctl program, which is not installed.",
}
NOTHING_PLAYING = {
    "error": "nothing is playing",
    "say": "Say nothing is playing right now.",
}
NO_SUCH_PLAYER = {
    "error": "that player is not running",
    "say": "Say that player is not running.",
}
BAD_ACTION = {
    "error": "unknown action",
    "say": "Say you can play, pause, skip, go back, or change the volume.",
}
NEEDS_LEVEL = {
    "error": "no volume level given",
    "say": "Ask for a volume level from 0 to 100 percent.",
}
NO_VOLUME = {
    "error": "that player cannot change its volume",
    "say": "Say that player does not allow volume changes.",
}
FAILED = {
    "error": "the player did not answer",
    "say": "Say the player did not respond.",
}


class Missing(Exception):
    """`playerctl` is not on the PATH."""


class Failed(Exception):
    """`playerctl` timed out or could not be started."""


def installed() -> bool:
    return shutil.which(PROGRAM) is not None


def names(text: str) -> list[str]:
    """A comma-separated setting as clean, lower-case names; empty entries are dropped."""
    return [part.strip().lower() for part in str(text or "").split(",") if part.strip()]


def bad_names(text: str) -> list[str]:
    return [name for name in names(text) if not NAME_RE.match(name)]


def base(name: str) -> str:
    """`firefox.instance1234` -> `firefox`: what a person calls the player."""
    return name.split(".", 1)[0]


def matches(name: str, wanted: str) -> bool:
    low, wanted = name.lower(), wanted.lower()
    return low == wanted or base(low) == wanted or low.startswith(wanted)


async def run(*args: str) -> tuple[int, str]:
    """(exit code, standard output) of `playerctl <args>`; raises Missing or Failed."""
    exe = shutil.which(PROGRAM)
    if exe is None:
        raise Missing
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=child_env(),
        )
    except FileNotFoundError:
        raise Missing from None
    except OSError:
        raise Failed from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), CALL_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise Failed from None
    except BaseException:
        proc.kill()
        raise
    return proc.returncode, out.decode("utf-8", "replace")


def clean(text: str) -> str:
    text = CONTROL_CHARS.sub(" ", text).strip()
    return text if len(text) <= TEXT_MAX_CHARS else text[: TEXT_MAX_CHARS - 1].rstrip() + "…"


async def players(ignore: list[str]) -> list[str]:
    """The running players, most recently active first, without the ignored ones."""
    code, out = await run("-l")
    found = [line.strip() for line in out.splitlines() if NAME_RE.match(line.strip())]
    if code != 0:
        found = []
    return [n for n in found if not any(matches(n, skip) for skip in ignore)]


async def status(player: str) -> str:
    code, out = await run("-p", player, "status")
    return out.strip() if code == 0 else ""


async def pick(config, asked: str) -> str | None:
    """The player to use: the one asked for, else the configured one when it runs, else the one
    playing now, else the most recent. None when nothing runs (or none matches `asked`)."""
    ignore = names(config["ignore_players"])
    running = await players(ignore)
    if not running:
        return None
    for wanted in (asked, str(config["player"]).strip()):
        if wanted:
            for name in running:
                if matches(name, wanted):
                    return name
            if wanted == asked:
                return ""  # asked for by name and not running: never fall back to another
    for name in running:
        if await status(name) == "Playing":
            return name
    return running[0]


def asked_player(value) -> str:
    """The model's `player` argument, or "" for none; a value that is not a player name reads
    as one that is not running."""
    text = str(value or "").strip().lower()
    return text if not text or NAME_RE.match(text) else "?"


def action_word(value) -> str:
    word = re.sub(r"[\s-]+", "_", str(value or "").strip().lower())
    return ALIASES.get(word, word)


def percent(text: str) -> int | None:
    try:
        return round(float(text) * 100)
    except ValueError:
        return None


def level_fraction(value) -> float | None:
    """A spoken volume level (0-100 percent) as playerctl's 0.0-1.0; None if it is not one."""
    try:
        level = float(str(value).strip().rstrip("%"))
    except ValueError:
        return None
    if not 0 <= level <= 100 or level != level:
        return None
    return level / 100


async def volume_of(player: str) -> int | None:
    code, out = await run("-p", player, "volume")
    return percent(out.strip()) if code == 0 else None


async def control(ctx, action, player, level) -> dict:
    word = action_word(action)
    if word not in ACTIONS:
        return dict(BAD_ACTION)
    fraction = None
    if word == "volume_set":
        fraction = level_fraction(level)
        if fraction is None:
            return dict(NEEDS_LEVEL)
    try:
        target = await pick(ctx.config, asked_player(player))
        if target is None:
            return dict(NOTHING_PLAYING)
        if target in ("", "?"):
            return dict(NO_SUCH_PLAYER)
        if word in COMMANDS:
            code, _ = await run("-p", target, COMMANDS[word])
            volume = None
        else:
            step = float(ctx.config["volume_step"])
            if word == "volume_set":
                argument = f"{fraction:g}"
            else:
                argument = f"{step:g}" + ("+" if word == "volume_up" else "-")
            code, _ = await run("-p", target, "volume", argument)
            if code != 0:
                return dict(NO_VOLUME)
            volume = await volume_of(target)
    except Missing:
        return dict(NO_PLAYERCTL)
    except Failed:
        ctx.log.warning("media: playerctl timed out or could not start")
        return dict(FAILED)
    if code != 0:
        return dict(FAILED)
    say = (
        "Say the new volume as a percent."
        if word.startswith("volume")
        else "Say it is done in a few words."
    )
    return {"action": word, "player": base(target), "volume": volume, "say": say}


async def now_playing(ctx) -> dict:
    try:
        target = await pick(ctx.config, "")
        if target is None:
            return nothing()
        state = await status(target)
        code, title = await run("-p", target, "metadata", "title")
        title = clean(title) if code == 0 else ""
        code, artist = await run("-p", target, "metadata", "artist")
        artist = clean(artist) if code == 0 else ""
    except Missing:
        return dict(NO_PLAYERCTL)
    except Failed:
        ctx.log.warning("media: playerctl timed out or could not start")
        return dict(FAILED)
    if not title:
        return nothing()
    return {
        "title": title,
        "artist": artist or None,
        "player": base(target),
        "status": state or None,
        "say": "Say the title and artist briefly, and whether it is paused.",
    }


def nothing() -> dict:
    return {
        "title": None,
        "artist": None,
        "player": None,
        "status": None,
        "say": "Say nothing is playing right now.",
    }

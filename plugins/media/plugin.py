"""Media: two tools, `media_control` and `media_now_playing`, that drive the desktop's music and
video players through `playerctl` (MPRIS). The playerctl work and the answers are in media.py;
this module holds the declarations and the load checks. Nothing here can buy anything or open
a link: `playerctl` is only asked to play, pause, skip, read the track and set the volume."""

from __future__ import annotations

from speakrail.plugin_api import Plugin

from . import media

plugin = Plugin()

# Up to four playerctl calls (list, status, the action, the volume read), each limited by
# media.CALL_TIMEOUT_S; this is the stop for all of them together.
TOOL_TIMEOUT_S = 12.0

CONTROL_SPEC = {
    "description": "Control the music or video player: play, pause, skip, go back, volume.",
    "args": {
        "action": "enum:play|pause|toggle|next|previous|volume_up|volume_down|volume_set",
        "player?": "string",
        "level?": "number",
    },
    "arg_descriptions": {
        "action": "What to do; toggle plays a paused player and pauses a playing one.",
        "player": "A player by name, such as spotify; leave it out for the one in use.",
        "level": "For volume_set: the volume from 0 to 100 percent.",
    },
}
NOW_PLAYING_SPEC = {
    "description": "Say what song or video is playing now, and in which player.",
    "args": {},
}


@plugin.tool("media_control", CONTROL_SPEC, timeout_s=TOOL_TIMEOUT_S)
async def media_control(ctx, action="", player="", level=None):
    return await media.control(ctx, action, player, level)


@plugin.tool("media_now_playing", NOW_PLAYING_SPEC, timeout_s=TOOL_TIMEOUT_S)
async def media_now_playing(ctx):
    return await media.now_playing(ctx)


@plugin.check
def playerctl_installed(ctx):
    if not media.installed():
        return "playerctl is not installed (install the playerctl package)"
    return None


@plugin.check
def player_name_valid(ctx):
    player = str(ctx.config["player"]).strip()
    if player and not media.NAME_RE.match(player):
        return "player must be a name such as spotify (letters, digits, . _ -)"
    return None


@plugin.check
def ignore_names_valid(ctx):
    if media.bad_names(ctx.config["ignore_players"]):
        return "ignore_players must be comma-separated names such as firefox,chromium"
    return None


@plugin.check
def step_in_range(ctx):
    if not 0.01 <= ctx.config["volume_step"] <= 0.5:
        return "volume_step must be between 0.01 and 0.5"
    return None

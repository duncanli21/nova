# Media plugin

Voice control of the music and video players on this computer. Say "pause", "next song", "go
back", "turn it up", "set the volume to 30" or "what's playing" and Nova asks the player through
`playerctl`, a small program that talks to every player that follows the desktop's standard
(MPRIS): Spotify, VLC, mpv, Firefox and Chrome tabs, Rhythmbox, and most others on Linux.

Two tools:

- `media_control` (`action`, optional `player` and `level`): `action` is `play`, `pause`, `toggle`, `next`,
  `previous`, `volume_up`, `volume_down` or `volume_set` (with `level`, 0 to 100 percent).
  `player` names one player, such as `spotify`; leave it out for the one in use.
- `media_now_playing` (no arguments): the title and artist of what is playing, which player it is in, and
  whether it is playing or paused.

It is off until you switch it on. It contacts nothing: it only runs `playerctl` on this machine,
without a shell and with a two-second limit per call. It can play, pause, skip, read the track and
set the volume, and nothing else: it cannot open a link, start a purchase or change what a player
has queued.

## Install `playerctl`

The plugin needs the `playerctl` program. If it is missing the plugin is skipped when Nova starts,
and `python -m speakrail plugin list` says why: `playerctl is not installed (install the playerctl
package)`. Install it from your distribution:

| System | Command |
| --- | --- |
| Arch | `sudo pacman -S playerctl` |
| Debian, Ubuntu | `sudo apt install playerctl` |
| Fedora | `sudo dnf install playerctl` |

Check it works: start a player, then run `playerctl status`. "No players found" means nothing that
`playerctl` can see is running (that is fine, Nova then says nothing is playing).

## Settings

Set them in `<home>/nova.toml` under `[plugins.media]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise). Each key can also be set with `NOVA_PLUGIN_MEDIA_<KEY>` (upper case), which wins
over the file. There is no drawer control. The plugin is off until the table has `enabled = true`;
restart Nova after a change.

```toml
[plugins.media]
enabled = true
player = "spotify"
ignore_players = "firefox,chromium"
volume_step = 0.1
```

### `player`

**Where to set it:** `[plugins.media] player`, or `NOVA_PLUGIN_MEDIA_PLAYER`.

**What it does:** the player to control when more than one is running, by the name `playerctl -l`
shows (`spotify`, `vlc`, `mpv`).

**Default and values:** `""` (no favourite: the player that is playing now, else the one used most
recently). Letters, digits, `.`, `_` and `-` only. A name matches a player's name or the start of
it, so `firefox` finds `firefox.instance1234`. If the favourite is not running, Nova uses the
default choice instead. A player the user names out loud always wins over this.

**When to change it:** "pause" stops the wrong thing, or a paused music player is passed over for
something else. Set it to your music player.

**Trade-off:** while the favourite runs it gets every command, even when another player is the one
making sound; say the other player's name ("pause the video") to reach it.

```toml
player = "spotify"
```

### `ignore_players`

**Where to set it:** `[plugins.media] ignore_players`, or `NOVA_PLUGIN_MEDIA_IGNORE_PLAYERS`.

**What it does:** players that Nova never controls or reports, written as names separated by commas.

**Default and values:** `""` (none ignored). A string, not a list: `"firefox,chromium"`. Spaces
around the commas are fine; the same name rules as `player` apply, and a bad name skips the plugin.

**When to change it:** "what's playing" describes a browser tab's autoplaying video, or "pause"
hits the browser instead of the music.

**Trade-off:** an ignored player cannot be controlled by voice at all, even by naming it.

```toml
ignore_players = "firefox,chromium"
```

### `volume_step`

**Where to set it:** `[plugins.media] volume_step`, or `NOVA_PLUGIN_MEDIA_VOLUME_STEP`.

**What it does:** how much one "volume up" or "volume down" moves the player's own volume, as a
fraction of full volume. `0.1` is ten percent. This is the player's volume, not the computer's.

**Default and values:** `0.1`; from `0.01` to `0.5`. Write it as a decimal (`0.1`, not `10%`).

**When to change it:** "turn it up" is too small a nudge (raise it) or jumps past the right level
(lower it).

**Trade-off:** a large step is quick but coarse; a small one needs several "turn it up" in a row.
"Set the volume to 30" is exact whatever the step.

```toml
volume_step = 0.05
```

## What it says

One short sentence, worded by the model from the tool's result: a few words after a control
("Paused."), the title and artist for what is playing ("So What by Miles Davis, in Spotify"), the
new volume ("Volume is 60 percent"), and "Nothing is playing right now" when no player runs.
The title and artist come from the player and are cleaned and cut to 100 characters first, since a
web page can name its own tab.

## Limits

- Some players do not allow volume changes through `playerctl`: Nova says so.
- `next` and `previous` do nothing in a player with no queue; `playerctl` does not report that.
- "Most recent" is the order `playerctl -l` gives, which is the player that last changed state.

## Troubleshooting by symptom

| Symptom | What to look at |
| --- | --- |
| The plugin is not in `plugin list` or is "skipped" | [Install `playerctl`](#install-playerctl); then the reason `plugin list` prints |
| "Nothing is playing" while music plays | Run `playerctl -l`: if the player is missing there, it does not support MPRIS; if it is listed, check [`ignore_players`](#ignore_players) |
| Commands go to the wrong player | [`player`](#player) and [`ignore_players`](#ignore_players), or name the player aloud |
| "Turn it up" moves too little or too much | [`volume_step`](#volume_step) |
| "That player does not allow volume changes" | The player does not support it; use the system volume instead |

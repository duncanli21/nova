# System check plugin

Quick read-only health checks of the machine Nova runs on (written for Arch Linux: the update check uses its package manager), through one tool, `system_check`:
`disk` (free space on / and /home), `memory` (RAM and swap), `gpu` (VRAM, load, temperature;
AMD's sysfs files), `nova` (the assistant's own health: how full the context of the latest saved
session is, and the speech engines' status), `network` (is the internet up, ping) and `updates`
(pending system updates, with `checkupdates` from Arch's pacman-contrib). Nothing changes the
system. Linux only: elsewhere the plugin is skipped with the reason. It is off until you switch it
on.

## What it contacts

The `network` check pings `1.1.1.1`. The `updates` check runs `checkupdates`, which downloads the
package lists from your configured mirrors into a private copy. No secrets.

## Settings

In `<home>/nova.toml` under `[plugins.system_check]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise); each key can also be set with `NOVA_PLUGIN_SYSTEM_CHECK_<KEY>` (upper case), which
wins over the file. The plugin is off until you set `enabled = true`.

```toml
[plugins.system_check]
enabled = true
sessions_dir = "/home/me/voice/sessions"
status_command = ["/path/to/nova/scripts/amd/novactl.sh", "status"]
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `sessions_dir` | `""`; a folder path | Where the server saves sessions (core's `SESSIONS_DIR`). The `nova` check reads the newest `status.json` there for the context numbers; empty makes the check say no sessions directory is set. Set it to the same folder as `SESSIONS_DIR` to get those numbers; nothing else changes. |
| `status_command` | `[]`; an argv list, no shell | A command that prints the speech engines' status; a line starting with `running` means they are up. Set it to `scripts/amd/novactl.sh status` from your checkout, as a full path (or equivalent) so the `nova` check covers the engines; empty leaves them out. A wrong command is reported by its error's kind only, never with its path. |

Before this plugin the `nova` check read `SESSIONS_DIR` and `SPEAKRAIL_SRCTL` itself, so both parts
worked out of the box. Now it shows engine status only once `status_command` is set, and context
numbers only once `sessions_dir` is set. `SESSIONS_DIR` and `SPEAKRAIL_SRCTL` stay core settings
(the server's session folder, the drawer's restart script), so no variable stops working; set the two
settings above to the same places. A failing status command is reported by its error's kind only,
never with its path.

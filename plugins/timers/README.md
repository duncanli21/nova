# Timers plugin

Named countdown timers: "set a timer for 10 minutes", "how long is left on the pasta timer",
"cancel the tea timer" (`set_timer`, `list_timers`, `cancel_timer`). When a timer ends, every open
conversation says so, and its page rings and shows "⏰ <label> timer". With no conversation open
the phone gets a push through whatever plugin fills the `notify` slot (the `home_assistant`
plugin), titled with the assistant's name. The settings drawer has a Timers section with a Cancel
button per timer. It is off until you switch it on.

Timers are saved in `timers.json` in the plugin's data folder (`plugin_data/timers/` in the home)
and re-armed when Nova starts, with the time each one had left; a timer is written when it is set,
cancelled or rung. A timer that came due while Nova was restarting is said once, at the first
conversation after the start: "Your <label> timer went off while I was restarting". An unreadable
file is kept beside it as `timers.json.bad` and the plugin starts with no timers. At most 24 hours,
at least 1 second; labels are unique.

## What it contacts

Nothing by itself. A push goes to whatever fills the `notify` slot. No secrets.

## Settings

None besides switching it on, in `<home>/nova.toml` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise):

```toml
[plugins.timers]
enabled = true
```

# Home Assistant plugin

Lets the assistant read and control your house through your own Home Assistant server: lights and
other devices, to-do and shopping lists, and phone notifications. It also keeps reminders: a to-do
with a time is saved in Home Assistant, then spoken and pushed to your phone when it is due.

## What it contacts

Only your own Home Assistant server, at the `url` you set (the manifest says so). It does not send
conversation text to a hosted model (`hosted_model = false`).

## Settings

In `<home>/nova.toml` under `[plugins.home_assistant]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise); each key can also be set with `NOVA_PLUGIN_HOME_ASSISTANT_<KEY>` (upper case),
which wins over the file. The plugin is off until you set `enabled = true`.

```toml
[plugins.home_assistant]
enabled = true
url = "http://homeassistant.local:8123"
notify = "notify.mobile_app_phone"
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `url` | empty; the server's address | Address of your Home Assistant server. Set it before enabling the plugin; a wrong address makes every tool answer that it cannot reach the server. |
| `allow` | `[]`; device types | Extra device types voice may control. Locks, alarm panels, covers, valves and scripts are refused unless listed (`allow = ["script"]`); add one only when you want voice to reach it. Each addition is something a mistaken phrase can open or turn off. |
| `area_floors` | `[]`; `"Room=floor"` entries | Rooms Home Assistant has no floor for. Add these so "upstairs" works; a wrong floor sends the wrong room's devices. |
| `notify` | empty; `domain.service` | The phone's notify service, for example `notify.mobile_app_phone`. Set it for phone pushes; empty means no pushes, so a due reminder is only spoken. |
| `reminders` | `true` | Speak and push a timed to-do when it is due. With `false` the to-do is still saved in Home Assistant with its due time, and Nova speaks and pushes nothing. |

### What voice can and cannot switch

Voice controls lights, fans, switches, `input_boolean` helpers, scenes, the thermostat and media
players. It refuses `lock`, `alarm_control_panel`, `cover` (Home Assistant's garage doors are
covers), `valve` and `script` unless you list that type in `allow`.

The refusal goes by device type, not by what a device is wired to. A garage opener, door strike or
gate that Home Assistant shows as a `switch` or an `input_boolean` (or that a scene triggers) is
**not** refused. The plugin has no per-device exclude list, so expose only entities you would let a
guest press. To keep such a device out of voice's reach, make Home Assistant present it as what it
is: a `cover` (a template or MQTT cover with the `garage` device class) or a `lock`, which voice
refuses until you list that type in `allow`. A script that drives a garage opener is refused by
default, which is another reason to leave `script` out of `allow`.

`plugin list` shows the plugin as `skipped`, with the reason, until `url` and the secret are set.

## The secret

`HA_TOKEN` is a long-lived access token from your Home Assistant profile page. Put it in
`<home>/secrets.env` as `HA_TOKEN=...` or export it. It is never logged and never goes to the model.

## Reminders

With `reminders = false` a timed to-do is still saved in Home Assistant with its time, and Nova
runs nothing of its own. With `true` they are kept in
`<home>/plugin_data/home_assistant/reminders.json` (an old `reminders.json` in the home folder
is not read: move it there to keep its reminders). One that comes due while Nova is stopped is
sent once, marked late, when it starts again.

The settings drawer has a `Reminders` section, soonest first, with the time left (or `overdue`) and
a Delete button for each. With `reminders = false` the section is not shown.

## Time limits

A tool call is cut off after the time its requests were allowed together plus 2 s: `home_status`
20 s, `home_control` 135 s, `todo_list` 30 s, `todo_done` 110 s. Core waits 30 s for a list add and
12 s for a push. Once an add has gone through, a failed read of the count only leaves the count out
of the answer. Errors the assistant hears never contain the address or the token.

`todo_done` with no list named reads at most 8 lists; for an item on a further list, name the list
(a named list is read wherever it is) and the answer says how many lists it looked in.

## Tests

`PYTHONPATH=nova_core/src .venv/bin/python -m pytest plugins/home_assistant`. They fake the server.

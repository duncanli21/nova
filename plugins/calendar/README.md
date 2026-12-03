# Calendar plugin

Lets the assistant read events from iCloud calendars: what is on a day or over a few days, or the
next events matching some words ("when is my next dentist appointment"). It is read-only: it sends
only CalDAV `PROPFIND` and `REPORT` requests, so nothing can be written or deleted.

## What it contacts

`caldav.icloud.com`, which redirects to numbered hosts under `icloud.com` (`*.icloud.com` in the
manifest), with your Apple ID and an app-specific password. It does not send conversation
text to a hosted model (`hosted_model = false` in `plugin.toml`).

## Settings

In `<home>/nova.toml` under `[plugins.calendar]` (the home is `~/.nova` unless `NOVA_HOME` says
otherwise); each key can also be set with `NOVA_PLUGIN_CALENDAR_<KEY>` (upper case), which wins
over the file. The plugin is off until you set `enabled = true`.

```toml
[plugins.calendar]
enabled = true
user = "you@example.com"        # the Apple ID the calendars belong to
calendars = ["Home", "Work"]    # display names; only these are ever read
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `user` | empty; the Apple ID's address | The account the calendars belong to. Set it to your Apple ID; a wrong one makes every read fail. |
| `calendars` | `[]`; a list of calendar names | The only calendars the assistant may read. Set the names you want it to see; sharing a calendar with the account does not add it here, and a name that is not on the account is ignored. More calendars mean more to search and a possible "which one?" question. |

`plugin list` shows the plugin as `skipped`, with the reason, until `user`, `calendars` and the secret are set.

## The secret

`ICLOUD_APP_PASSWORD` is an app-specific password created in the Apple Account settings; Apple's
support article "Sign in to apps with your Apple Account using app-specific passwords" explains how.
Put it in `<home>/secrets.env` as `ICLOUD_APP_PASSWORD=...` or export it.
It is never logged and never goes to the model. Use an app-specific password, not your Apple
Account password.

## Turn it on

Add the table above, put the secret in place, restart, then run `python -m speakrail plugin list`:
`calendar` should read `on`. For one run you can use `NOVA_PLUGIN_CALENDAR_ENABLED=true`,
`NOVA_PLUGIN_CALENDAR_USER=...` and `NOVA_PLUGIN_CALENDAR_CALENDARS='["Home"]'`.

## Tests

`PYTHONPATH=nova_core/src .venv/bin/python -m pytest plugins/calendar`. They fake the CalDAV
account and contact nothing.

# Plugins

A plugin is a folder with a `plugin.toml` and a `plugin.py`. Nova looks for them in `plugins/` of
the clone it runs from and in `<home>/plugins/`. An installed copy has only the second
([install.md](install.md#plugins-after-installing)).

Every plugin is off until `nova.toml` has `[plugins.<name>]` with `enabled = true`.
`config/nova.example.toml` has the table of each shipped plugin with every setting at its default.

`python -m speakrail plugin list` shows what was found, what is on and what each contacts.

The plugins that ship with the clone are listed in the [README](../README.md#plugins). To write
your own, copy `plugins/_template/`, a working example and a guide.

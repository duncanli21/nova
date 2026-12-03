# Obsidian plugin

Reads and writes notes in an Obsidian vault by voice: "make a note that...", "add to my trip ideas
note", "what's in my trip ideas note", "search my notes for soup" (`make_note`, `add_to_note`,
`read_note`, `search_notes`). A vault is a folder of Markdown files, so Obsidian does not need to
be running. It is off until you switch it on, and it refuses to load until you set `vault`.

The assistant does not know who is speaking, and guests talk to her. So the plugin touches only
the folders listed in `allowed`, one folder of its own (`Assistant`) by default, never the whole vault
unless you list `"."`. It never deletes, renames or moves a note, and `make_note` never replaces
one. A name, a `..` or a link cannot lead out of the allowed folders; an allowed folder or the
inbox that is itself a link, or hidden (`.obsidian`, `.git`), makes the plugin refuse to load.
Hidden folders inside an allowed folder are never read. Only regular files count as notes (a
named pipe or device is ignored). Writing is off by default: turn on `write_notes` yourself.

Lists and reminders stay with the house tools: the descriptions of the note tools tell the model
that to-do and shopping lists and reminders are not notes, and a note is for ideas and longer
text.

## What it contacts

Nothing. It reads and writes files in the folders you allow. No secrets.

## Settings

In `<home>/nova.toml` under `[plugins.obsidian]` (the home is `~/.nova` unless `NOVA_HOME` says
otherwise); each key can also be set with `NOVA_PLUGIN_OBSIDIAN_<KEY>` (upper case), which wins
over the file. `vault` has no default: set it to your vault's folder. The plugin is off until you
set `enabled = true`.

```toml
[plugins.obsidian]
enabled = true
vault = "/path/to/your/vault"
allowed = ["Assistant"]
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `vault` | empty; a folder path | The vault folder. Set it before enabling the plugin; while it is empty or not a folder the plugin does not load, so it never guesses a folder. |
| `allowed` | `["Assistant"]`; folder paths relative to the vault, or `["."]` | The only folders of the vault the plugin touches, with everything inside them. Add a folder to let it read or write there; `"."` allows the whole vault, which exposes everything in it. |
| `inbox` | `"Assistant"`; one allowed folder or a folder inside one | Where new notes go, made when it is missing. Point it at your own inbox; a folder outside `allowed` is refused at load. |
| `read_notes` | `true` | Declares the read tools (`read_note`, `search_notes`). Turn it off to remove reading entirely; the assistant then cannot look at notes. |
| `write_notes` | `false` | Declares `make_note` and `add_to_note`. Off until you turn it on, because the assistant does not know who is speaking; on means anything said near the microphone can add a note in the allowed folders. |
| `read_chars` | `3000`; characters | The most of a note that `read_note` gives; a longer note comes back cut (`cut = true`) and the assistant summarises it instead of reading it out. Raise it to read long notes whole; it spends context. |
| `write_chars` | `4000`; characters | The most characters one `make_note` or `add_to_note` saves. Raise it for long notes; a very long note is cut and the rest is lost. |
| `search_results` | `5`; whole number | The most notes `search_notes` gives, best first (name matches, then the most hits). Raise it for broad searches; more results spend context. |
| `snippet_chars` | `160`; characters | The most characters of the matching line shown for a note. Raise it for more context per hit; more characters per result. |

## How notes are named

A note's title becomes its file name with characters that file systems or Obsidian's link syntax
cannot take (`/ \ : * ? " < > | # ^ [ ]`) replaced by spaces, so "Meeting: budget" is
`Assistant/Meeting budget.md`. A new file starts with `# <title>`. Names are compared composed
(NFC) and ignoring case, and `make_note` refuses a name that differs from an existing note's only
in case. Titles are cut to 200 bytes, lose control and direction-override characters, and may not
be a Windows reserved name such as `CON`. `read_note` finds a note by its whole name, or by a part
of it when only one note has it. `add_to_note` writes, so it needs the whole name; otherwise it
answers with close names. A note stops taking additions at 1 MB. With `read_notes` off,
`add_to_note` answers "could not add" whether or not the note exists.

## Sync

If the vault also syncs to another device, a note written here while it is open there can conflict.
The plugin only appends or creates, never rewrites, which keeps conflicts small; allow a folder
you do not edit elsewhere.

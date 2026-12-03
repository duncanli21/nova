# Memory plugin

Lets the assistant keep facts about the household for later conversations (`remember`, `recall`,
`forget`), look back at short summaries of earlier conversations (`recall_conversations`), and
pick a conversation up again after a reconnect. Facts, summaries and the end of the last
conversation also go into the prompt of every new conversation. It is off until you switch it on.
With `auto = true` every finished conversation is sent to whatever fills the `helper` slot (a hosted
model, with the `hermes` plugin); with `auto = false`, the default, nothing leaves the machine.

## What it contacts

Nothing by itself: the facts and summaries are kept in a database in the plugin's data folder.
With `auto = true`, each finished conversation is sent to whatever fills the `helper` slot (the
`hermes` plugin, a hosted model by default) to write its summary and to pick out lasting facts.
That is why `auto` is off by default. The manifest says `hosted_model = false` because the plugin
itself does not call a model. There are no secrets.

## Settings

In `<home>/nova.toml` under `[plugins.memory]` (the home is `~/.nova` unless `NOVA_HOME` says
otherwise); each key can also be set with `NOVA_PLUGIN_MEMORY_<KEY>` (upper case), which wins over
the file. The plugin is off until you set `enabled = true`.

```toml
[plugins.memory]
enabled = true
auto = false
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `max_chars` | `1500`; characters | The most characters of facts that go into every prompt, pinned facts first, then the most important and newest. Raise it when useful facts are missing; above about 3900 the check refuses the plugin, because core leaves out a prompt fact of more than 4000 characters (`plugin_fact_max_chars`; lower that and keep `max_chars` and `digest_chars` under it). More characters take prompt space from the conversation. |
| `auto` | `false` | After each conversation, ask the helper for a summary (at least `digest_min_turns` things said by you) and for lasting facts (at least 3). Turn it on to make memory build itself; it sends the whole conversation to the helper, which may be a hosted model, and costs time after each chat. |
| `digest_days` | `3.0`; days | The prompt gets the summaries of conversations from the last this-many days. Raise it to remember further back; more summaries take prompt space. |
| `digest_chars` | `700`; characters | The most characters of those summaries, newest first. Raise it for more detail; above 4000 the check refuses the plugin, for the same reason as `max_chars`. |
| `digest_min_turns` | `2`; whole turns | A conversation needs this many things said by you to get a summary. Raise it to skip short chats; a high value means short chats are never remembered. |
| `continuity_min` | `30.0`; minutes | A new conversation within this many minutes of the last one starts with the end of it, and leaves out the summary of that one. `0` turns it off. Raise it to keep a thread across longer breaks; it reuses context that may be stale. |

The facts, the summaries and the end of the last conversation go into the prompt where
`[plugins.memory]` stands among the plugin tables of `nova.toml`: list it last to keep them after
every other plugin's facts, where they were before the plugin.

These replace the variables `SPEAKRAIL_MEMORY_AUTO`, `SPEAKRAIL_MEMORY_MAX_CHARS`,
`SPEAKRAIL_DIGEST_DAYS`, `SPEAKRAIL_DIGEST_CHARS`, `SPEAKRAIL_DIGEST_MIN_TURNS` and
`SPEAKRAIL_CONTINUITY_MIN`, and `[context] continuity_min` of `nova.toml`; Nova names any that is
still set when it starts. `SPEAKRAIL_MEMORY_MODEL` is `helper_model` of the `hermes` plugin now.

## Where things are kept

In `<home>/plugin_data/memory/`: `nova.db` (with `nova.db-wal` and `nova.db-shm` while it is in
use), `nova-memory.md` (a read-only list of the facts, rewritten after every change), `memory.jsonl`
(an audit line for every change) and `last_session.json`. A fact that is replaced or forgotten is
marked, not deleted, so `nova.db` keeps the history. File permissions are the process's umask, as
before.

### Moving an existing memory

Before this plugin the same files lived in the home folder: `memory/nova.db`, `nova-memory.md`,
`logs/memory.jsonl` and `last_session.json`. They are not read from there. To keep them, stop
Nova, then move `nova.db` together with `nova.db-wal` and `nova.db-shm` (if they exist), and the
other three, into `<home>/plugin_data/memory/` (the files keep their names, except that
`memory.jsonl` is no longer in a `logs` folder). Do it before the plugin has ever run: its first
start makes a fresh `nova.db`, and an old one copied over that, beside a stale `nova.db-wal`, can
be damaged. Then enable the plugin.

## The drawer

A `Memory` section lists the facts, newest first, with a Forget button on each (it asks first). It
shows at most 50 facts and cuts each at 200 characters; `recall` and the prompt are not limited by
that. Forgetting removes exactly the fact on the row, and is audited as `user`, session `drawer`.
A row id that is not plain digits is answered with `{"error": "id must be a number"}`.

## Time limits

A tool call is cut off after the time the store may wait for another writer plus 2 s: `recall` and
`recall_conversations` 22 s, `forget` 42 s, `remember` 62 s. The summary is given 90 s and the fact
extraction 120 s by the helper, and a helper that ignores its limit is given up on 5 s later.

## Tests

From the repository root: `PYTHONPATH=nova_core/src python -m pytest plugins/memory/tests -q`.
Nothing contacts a network; the helper is a fake.

# Thinking sounds plugin

Says one short filler, such as "Hmm." or "Hmm, let me think.", when a reply is slow to start.
The pause then sounds like thinking rather than silence. It is off until you switch it on.

## What it does

- When the user's turn ends and the reply has not started its audio within `delay_s` (1.2
  seconds by default), one filler is played from the current voice's phrase cache.
- One is also played when a tool call or an agent hand-off starts while no reply audio is
  playing.
- At most one filler is said per wait. A fast reply cancels the wait: no filler plays.
- A filler never interrupts a reply that is already speaking, and barge-in stops it as it stops
  any reply audio.
- The filler is a random pick from `fillers`, never the one said last.
- A filler is not in the model's context, the transcript or the page; it is only audio.
- Audio comes only from the phrase cache of the voice in use. The plugin's phrases are rendered
  into that cache with the voice's other phrases, in the background while nothing is spoken. A
  filler not cached yet for the voice is skipped: nothing is synthesized while a reply waits.

## Turning it on and off

`enabled = true` in the plugin's table turns the plugin on. Whether fillers are on is a live
setting, `thinking_sounds`: `POST /api/settings {"thinking_sounds": true}` (or `false`) from the
settings drawer's API, saved in `settings.json` with the other drawer settings and applied from
the next turn. Until it is set, the plugin's `on` key (true by default) decides.

## What it contacts

Nothing. No secrets.

## Settings

In `<home>/nova.toml` under `[plugins.thinking_sounds]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise); each key can also be set with `NOVA_PLUGIN_THINKING_SOUNDS_<KEY>` (upper case),
which wins over the file. The plugin is off until you set `enabled = true`; the drawer's switch and
filler wait are the live controls. `NOVA_PLUGIN_THINKING_SOUNDS_ON=false` is the same as
`on = false` for one run.

```toml
[plugins.thinking_sounds]
enabled = true
delay_s = 1.2
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `on` | `true` | Whether the fillers are on until the drawer's switch says otherwise. Set `false` to start with them off; the drawer switch still works. |
| `delay_s` | `1.2`; seconds greater than 0 | How long a reply may go without audio before one filler is said. Raise it for fewer fillers; lower it to cover shorter waits and sound busier. |
| `fillers` | `["Hmm.", "Hmm, let me think.", "Um,", "Let's see..."]`; a list of phrases | What may be said; only phrases already rendered for the current voice are used, and a blank one is left out. Add phrases for variety (a new voice renders them in the background); an uncached phrase is skipped. |

The drawer's Audio section has the switch and, under it, the filler wait (0.2 to 3 seconds), which
applies from the next reply and overrides `delay_s` until cleared.

## Known limits

- The fillers are rendered per voice by the phrase cache, so a new voice has none until its
  clips are made; until then no filler plays for that voice.
- Changing `fillers` needs a restart: the plugin loads at server start and the cache renders its
  phrases then.

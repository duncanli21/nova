# Voice moods plugin

Lets the assistant colour a reply's delivery. It may start a reply with one mood tag, such as
`[excited]` or `[whisper]`. The tag is never spoken, never shown on the page and never in the
transcript; the reply's speech is rendered with that mood's instruction and a stronger guidance
(`cfg_scale`), so the voice sounds excited, whispers, and so on. It is off until you switch it on.

It works with the Breeze speech engine. Another engine is not told about moods and gets no mood;
a leading mood tag is still taken off its replies.

## What it does

- The moods are `warm`, `excited`, `dry`, `calm`, `whisper` and `serious`. A tag counts only as
  the first thing in a reply: `[excited] That is great news.`
- While moods are on, the system prompt has one short fact that lists the moods and tells the model
  to tag only when a non-neutral delivery clearly fits (most replies have no tag), never more than
  one, and only at the very start.
- The mood applies to that reply only; the next one is spoken as usual. Every part of the reply is
  spoken in it. The reply's first clause is then not taken from the phrase cache (those clips are
  rendered in the default delivery).
- A tag that is not a mood (`[giddy]`, `[excited!]`) is taken off at the start of a reply and the
  reply is spoken as usual. A known mood tag later in a reply is taken off too and does nothing;
  another bracket there is ordinary text (`[1]`, `[link](url)`). With moods switched off only a
  leading mood tag is taken off, so a bracket that is meant as speech is never touched.
- A bracket that does not close within 20 characters is ordinary text, and so is one whose closing
  bracket arrives more than 300 ms later: a model that stalls after `[` cannot hold the reply.
- The first audio does not wait for a tag: a reply that does not start with `[` is released at
  once, and one that does waits for at most 20 characters or 300 ms.
- The few words an interjection says (a live task talking while you talk) go through the same
  filter, so a mood tag on one is never spoken or shown either.
- The model's own context keeps the tag it wrote (the transcript and page do not show it), so
  it keeps tagging the way its prompt asks; with the tag taken out it would see only untagged
  replies and stop tagging.

## Turning it on and off

`enabled = true` in the plugin's table turns the plugin on. Whether moods are on is a live
setting, `voice_moods`: `POST /api/settings {"voice_moods": true}` (or `false`) from the settings
drawer's API, saved in `settings.json` with the other drawer settings and applied from the next
reply. Until it is set, the plugin's `on` key (true by default) decides.

Turning it on rebuilds the prompt in place from the next reply, as a persona switch does, because
the prompt fact is read when the conversation's system prompt is built; the conversation and the
standing instructions stay. Turning it off takes effect at once: replies are spoken without a mood,
a leading tag is still taken off, and the next rebuilt prompt has no mood fact.

## What it contacts

Nothing. No secrets.

## Settings

In `<home>/nova.toml` under `[plugins.voice_moods]` (the home is `~/.nova` unless `NOVA_HOME` says
otherwise); each key can also be set with `NOVA_PLUGIN_VOICE_MOODS_<KEY>` (upper case), which wins
over the file. The plugin is off until you set `enabled = true`; the drawer's mood switch is the
live on/off control. `NOVA_PLUGIN_VOICE_MOODS_ON=false` is the same as `on = false` for one run.

```toml
[plugins.voice_moods]
enabled = true
cfg_scale = 1.8
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `on` | `true` | Whether moods are on until the drawer's switch says otherwise. Set `false` to start with moods off; the drawer switch still works. |
| `cfg_scale` | `1.8`; held to `1.0` to `2.0` | Guidance strength for a reply with a mood: `1.0` turns guidance off, so the instruction changes nothing, and Breeze gets harsh above about 2. Raise it for a stronger mood; it costs more compute for each tagged reply. |
| `mood_warm` | `"Speak warmly and kindly, with a gentle smile in the voice."`; text | The instruction for the `[warm]` tag. Change the wording to shape the voice; blank it to remove that mood from the prompt and the tags that count. |
| `mood_excited` | `"Speak with energy and excitement, upbeat and lively."`; text | The instruction for `[excited]`. Same change and trade-off as `mood_warm`. |
| `mood_dry` | `"Speak in a dry, deadpan tone with understated sarcasm."`; text | The instruction for `[dry]`. Same change and trade-off as `mood_warm`. |
| `mood_calm` | `"Speak slowly and calmly, soothing and relaxed."`; text | The instruction for `[calm]`. Same change and trade-off as `mood_warm`. |
| `mood_whisper` | `"Whisper softly, close and quiet."`; text | The instruction for `[whisper]`. Same change and trade-off as `mood_warm`. |
| `mood_serious` | `"Speak in a serious, measured and grave tone."`; text | The instruction for `[serious]`. Same change and trade-off as `mood_warm`. |
| `voices_allow` | `[]` (every voice); voice ids | Only these voices get moods. List the voices that sound good with them; every other voice never does. |
| `voices_deny` | `[]`; voice ids | These voices never get moods, even if allowed. Use it to keep a voice plain; a voice in both lists is denied. |

A blank `mood_*` leaves that mood out of the prompt and of the tags that count. Voices are named as
the settings drawer names them (a saved voice's id; a voice cloned from a clip by its file name).
Only Breeze voices can speak moods.

## Known limits

- The prompt fact does not know the voice, so a voice on the deny list still sees it; its tags
  are stripped and have no effect.
- Only the six moods exist. Their texts can be changed, but a new mood name cannot be added.
- While moods are on, a square bracket at the start of a reply that is meant as speech (such as
  `[1]`) is read as a tag and removed.

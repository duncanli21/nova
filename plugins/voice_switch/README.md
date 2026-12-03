# Voice switch plugin

Switches the assistant's speaking voice by voice. Any voice the speech server lists can be
picked (the ones the settings drawer's voice list shows). It needs the Breeze speech engine,
the only one that can change voice while running; with another engine no voice is listed and
nothing switches. It is off until you switch it on.

| Say | What happens |
| --- | --- |
| "switch to <voice> voice", "use <voice> voice" | that voice |
| "switch back to normal voice", "switch back to default voice", "switch to normal voice", "switch to default voice" | the voice the settings give (`voice` in `nova.toml`, or the engine's own) |

Every form also takes "your", "the" or "my" before the name: "switch to your bogo voice", "use
the anna voice". The determiner is optional and never replaces "voice" after the name, so
"I like the anna voice actors" and "the anna voice" do nothing. There is no "<voice> voice
please" and no "use the normal voice": spoken in the middle of a sentence ("I use the default
voice") they would switch.

A voice's id is said with `-` and `_` as spaces, in any case: `cartoon-evil` is "cartoon
evil". A single digit may be heard as the digit or its word: `narrator-3` is "narrator 3" or
"narrator three". A voice whose phrase would be longer than six words gets only the forms
that fit. Of two ids said alike (`a-b` and `a_b`, or `anna` and `my-anna` after a
determiner), the first the server lists gets the phrases. A voice called `normal` or
`default` gets none: those words mean the way back.

A name that is not listed ("switch to pirate voice") is no phrase and nothing happens: a
phrase handler cannot reply, so she hears it as ordinary speech. While the plugin is on, the
system prompt has two short sentences listing the voices by their spoken names (cut with "and
others" when there are very many), saying how the user switches, and telling her to say the
names when asked for one that is not listed and never to claim a switch that did not happen.

The pick is the setting the drawer's voice list saves, so it lasts across sessions and
restarts and the drawer shows it. "Switch back to normal voice" removes the saved pick, as the
drawer's reset does, also when the pick was the default's own id. The reply to the phrase is
in the new voice, with one exception: if she had already started a reply from your first
words (before the last word of the phrase) and none of its audio has played yet, that reply
is cut and made again in the new voice. If some of its audio has played, that reply finishes
in the old voice and the new one applies from the next reply.

The voices are listed when the server starts and when a session starts, and kept: a phrase
never asks the server. The session waits up to a second for that list before it hears you
and builds her prompt; a slower answer is used as soon as it arrives (the phrases are made
again, her prompt lists the new names from the next reset). A voice saved later has its
phrases from the next session (reload the page); no restart is needed. If the server could
not be reached, the list is the earlier one, or empty, and nothing switches; the log says so
once.

Only your own words count: never her own voice coming back through the microphone, and never
an early guess of the speech recogniser before your words are final.

## Known limits

A phrase counts wherever it comes in what you say, even across a short pause (a silence of
more than 2 seconds between two words breaks it), and it acts as soon as its last word is
heard: "I use the bogo voice on my phone" also switches. That is why each form needs a verb
before the name and "voice" after it.

Words after "voice" are not needed, so a voice id that is an ordinary word makes more
accidental switches: with a voice called `story` or `female`, "I'd switch to the story voice
for this" and "use my female voice recorder" both switch. Name voices with words you do not
say before "voice".

The first reply in a voice the server has not used lately waits while the server loads it.

## What it contacts

Nothing itself; core asks the speech server for its voice list, as the drawer does. No
secrets.

## Settings

None besides switching it on, in `<home>/nova.toml` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise):

```toml
[plugins.voice_switch]
enabled = true
```

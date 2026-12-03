# Persona switch plugin

Switches the assistant's persona by voice. Any persona the settings drawer lists can be picked:
the built-in ones (`nova`, `nova-witty`, `evil`, `butler`, `noir`, `coach`, `calm`) and every
persona file of your own (`<persona_dir>/<name>.md`). It is off until you switch it on.

| Say | What happens |
| --- | --- |
| "switch to <persona> mode", "switch to <persona> persona", "<persona> mode on", "activate <persona> mode", "enable <persona> mode" | that persona |
| "switch back to normal mode", "switch back to normal persona" | back to your own persona (the `persona` setting) |
| "<persona> mode off", "disable <persona> mode" | back to your own persona, only when she runs as that persona |

Every form that starts with a verb also takes "your", "the" or "my" before the name (not "a":
"switch to a calm mode of working" must not switch):
"switch to your butler persona", "activate the noir mode", "switch back to your normal persona".
"<persona> mode on" and "<persona> mode off" need nothing extra, because "the noir mode on"
already ends with "noir mode on". The determiner is optional and never replaces "mode" or
"persona" after the name, so "the normal mode of transport" and "back to normal" still do nothing.

A persona's name is said with `-` and `_` as spaces, in any case: `nova-witty` is "nova witty",
`my_pirate` is "my pirate". A persona whose phrase would be longer than six words gets only the
forms that fit; of two names said alike (`a-b` and `a_b`), the first in the drawer's order gets
the phrases.

While the plugin is on, the system prompt has two short sentences: they list the personas by
their spoken names (cut with "and others" when there are very many), say that the user switches
with "switch to <name> mode", and tell her not to say a switch happened unless it did. The list
is read when the session starts. Without them she did not know personas existed and answered
"I don't have a butler mode".

A name that is not listed, such as "switch to pirate mode" with no pirate persona, is no phrase
and nothing happens: a phrase handler cannot reply, and a phrase is made only from listed names,
so she hears it as ordinary speech and answers it herself.

The switch keeps the conversation. From her next reply the system prompt carries the new persona,
with every turn said so far still in it, so nothing already discussed is forgotten. If she is
still speaking when she hears it, she finishes that reply in the old voice first. The timeline
says `(persona -> noir)`. Saying an off phrase, or "switch back to normal mode", in normal mode does
nothing, and neither does "noir mode off" while she runs as another persona.

The switch lasts for the session. Going to sleep keeps it; a new conversation from the settings
drawer goes back to your own persona. It never changes your saved settings.

The phrases are made when a session first hears you. A persona file you add later has its
phrases from the next session (reload the page); no restart is needed.

Only your own words count: never her own voice coming back through the microphone, and never
an early guess of the speech recogniser before your words are final.

## Known limits

A phrase counts wherever it comes in what you say, even across a short pause (a silence of more
than 2 seconds between two words breaks it), and it acts as soon as its last word is heard, before
the rest of the sentence: "I said switch back to normal mode" also switches back, and every switch
rebuilds the prompt with the new persona. That is why each phrase says "mode" or "persona" after the name:
"switch to coach class", "switch to calm music" and "things went back to normal" do nothing. The phrases themselves still count mid-sentence: "is
the calm mode on?" and "enable my calm mode on the thermostat" switch to calm.

Started with `--persona X`, "switch back to normal mode" goes to your `persona` setting, not to
X, as the drawer's new conversation does.

A name that ends another one is said with it in "<persona> mode on": with a persona file
`witty.md` beside `nova-witty`, "nova witty mode on" also says "witty mode on". Both switches
happen, in the drawer's order, so she ends up as the one listed last. The other forms do not
have this.

## What it contacts

Nothing. No secrets.

## Settings

None besides switching it on, in `<home>/nova.toml` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise):

```toml
[plugins.persona_switch]
enabled = true
```

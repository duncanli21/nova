# Go away plugin

Dismisses the assistant without her name. While the wake word is on and she is awake, saying "go
away", "stop listening" or "go to sleep" puts her to sleep once her current reply has played (or
a few seconds later when no reply comes), exactly as "bye <name>" does; she then waits for her
name again. The timeline says `(wake gate: dismissed, sleeping after the reply)`. It is off
until you switch it on.

It needs the wake word on. With the wake word off there is no sleep to go to, so the phrases do
nothing; asleep, she does not hear them.

Only your own words count: never her own voice coming back through the microphone, and never
an early guess of the speech recogniser before your words are final.

## Known limit

A phrase counts wherever it comes in what you say, even across a short pause (a silence of more
than 2 seconds between two words breaks it): "I told the dog to go away" also sends her to sleep
after the reply.

## What it contacts

Nothing. No secrets.

## Settings

None besides switching it on, in `<home>/nova.toml` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise):

```toml
[plugins.go_away]
enabled = true
```

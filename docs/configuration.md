# Configuration

## How settings work

Most people change two or three settings and never open the rest. Start with
[Common changes](#common-changes) and [Troubleshooting by symptom](#troubleshooting-by-symptom);
everything else is reference.

Nova reads each setting from up to four places. If a setting appears in more than one, the
**later** place in this list wins:

1. **The layout.** A layout (also called a preset) is a ready-made file in `nova_core/configs/` that
   says which engines run, on which graphics card, and their tuned defaults. Your `nova.toml` names
   one (`layout = "..."`) and may adjust it with `[layout_override]` tables. See
   [The layout](#the-layout).
2. **`<home>/nova.toml`**: your own settings. `<home>` is `~/.nova` unless the `NOVA_HOME` variable
   says otherwise.
3. **Environment variables**: one per setting, named in each section below. Put them in
   `<home>/nova.env` for `scripts/amd/novactl.sh`, or export them before starting Nova.
4. **What the settings drawer saved.** The drawer is the settings panel in Nova's web page. It
   remembers the voice, persona and audio levels you pick, in `<home>/settings.json`, and those picks
   win over everything above. A command-line flag given to `speakrail run` wins over all of these
   for that run.

Secrets (API keys and passwords) go in `<home>/secrets.env`, never in `nova.toml`. Keep
`secrets.env` readable by you only (`chmod 600`). To start, copy `config/nova.example.toml` to
`<home>/nova.toml`. Every line there is commented out, so nothing changes until you remove the `#`
in front of a line and edit it.

Each setting below is named by its `nova.toml` table and key (`[wake] word`) and, on the same
heading, its environment variable. Plugin settings live in `[plugins.<name>]` and in each plugin's
README; see [Plugins](#plugins). Settings marked **Advanced** are for hand-built setups: most people
never need them, and they come after the common ones.

### Words used on this page

| Word | Plain meaning |
| --- | --- |
| **turn** | one go at speaking: from when you start talking until Nova decides you have finished |
| **turn head** (or "the head") | the small model that listens to your voice every 80 ms and guesses whether you have finished talking |
| **frame** | one 80 ms slice of audio, the unit the turn head works in (12.5 frames per second) |
| **probability, threshold, `tau`** | a confidence between 0 and 1 (1 = certain). A setting ending in `_tau` is the confidence needed before Nova acts. **Higher means more cautious** (acts later, fewer mistakes); **lower means more eager** (acts sooner, more false starts) |
| **recogniser** | the speech-to-text engine that turns your voice into words (also called ASR) |
| **speculative reply** | Nova starts working out an answer while you may still be talking, and throws it away if you carry on. It is how quick answers are possible |
| **peek** | asking the recogniser for the words heard so far, without waiting for a pause |
| **ducking** | Nova lowering its own volume while it hears you speak over it |
| **drawer** | the settings panel in Nova's web page |
| **home** | Nova's folder: `~/.nova`, or the one `NOVA_HOME` names |
| **layout / preset** | the same thing: a shipped file naming the engines and card a setup uses |
| **VRAM** | the memory on your graphics card |
| **tokens** | the pieces of text the language model counts; a word is roughly 1.3 tokens |

## Common changes

| I want to… | Change |
| --- | --- |
| Give the assistant a different name | [`[assistant] name`](#assistant-name--nova_assistant_name) |
| Change its character or manner | [the drawer's persona pick or `[assistant] persona`](#persona--persona) |
| Change the voice | [the drawer's voice pick or `[assistant] voice`](#voice--voice) |
| Use a wake word (or none) | [`[wake] word`](#wake-word--speakrail_wake) and [variants](#wake-variants--speakrail_wake_variants) |
| Set when Nova goes back to sleep | [`[wake] timeout_s`](#wake-timeout_s--speakrail_wake_timeout_s) |
| Stop Nova cutting me off | [`[turns] turn_tau`](#turns-turn_tau--turn_tau), [`silence_ms`](#turns-silence_ms--silence_ms) |
| Make Nova answer sooner | [`[turns] silence_ms`](#turns-silence_ms--silence_ms), [`spec_tau`](#turns-spec_tau--spec_tau) |
| Turn thinking sounds on or off | [the drawer switch](#thinking-sounds), [`[plugins.thinking_sounds]`](../plugins/thinking_sounds/README.md#settings) |
| Turn voice moods on or off | [the drawer switch](#voice-moods), [`[plugins.voice_moods]`](../plugins/voice_moods/README.md#settings) |
| Stop Nova lowering her voice while I talk | [`[audio] duck_gain`](#audio-duck_gain--speakrail_duck_gain) |
| Type what I say into other programs | [`[dictation] enabled`](#dictation-enabled--nova_dictation), [`typer`](#dictation-typer--nova_dictation_typer) |
| Let the engines start while a game runs | [`[gpu_guard]`](#the-gpu-guard) |
| Reach Nova from my phone over Tailscale | [the `tailscale` plugin](../plugins/tailscale/README.md#settings) |

## Troubleshooting by symptom

Find what you notice, then the setting to try. "Which way" says how to move it; change one thing at
a time and test. (Words like `tau` and "turn head" are explained in
[Words used on this page](#words-used-on-this-page).) Plugin settings are documented in that
plugin's README (the [Plugins](#plugins) table links each one).

| Symptom | Look at | Which way |
| --- | --- | --- |
| Nova cuts me off mid-sentence | [`turn_tau`](#turns-turn_tau--turn_tau), [`silence_ms`](#turns-silence_ms--silence_ms), [`early_tau`](#turns-early_tau--early_tau) | raise `turn_tau` first (try 0.95); then `silence_ms` (try 1300); then `early_tau`; keep `early_retest = true` |
| Slow to answer after I stop talking | [`silence_ms`](#turns-silence_ms--silence_ms), [`spec_tau`](#turns-spec_tau--spec_tau), [`early_tau`](#turns-early_tau--early_tau), [`early_retest`](#turns-early_retest--early_retest) | lower `silence_ms` first (try 700); then `spec_tau`, `early_tau`; `early_retest = false` answers about 145 ms sooner |
| Nova starts answering when I pause mid-sentence, then stops | [`hold_first_audio`](#turns-hold_first_audio--hold_first_audio), [`hold_first_audio_max_ms`](#turns-hold_first_audio_max_ms--hold_first_audio_max_ms), [`silence_ms`](#turns-silence_ms--silence_ms) | keep `hold_first_audio = true`; raise `hold_first_audio_max_ms` (try 1500); or raise `silence_ms` |
| Doesn't hear the wake word | [`word`](#wake-word--speakrail_wake), [`variants`](#wake-variants--speakrail_wake_variants), [`gap_ms`](#wake-gap_ms--speakrail_wake_gap_ms), [`in_phrase`](#wake-in_phrase--speakrail_wake_in_phrase) | use one plain word as the name; add the misspellings the log shows to `variants`; lower `gap_ms`; `in_phrase = true` |
| Wakes by accident | [`variants`](#wake-variants--speakrail_wake_variants), [`gap_ms`](#wake-gap_ms--speakrail_wake_gap_ms), [`in_phrase`](#wake-in_phrase--speakrail_wake_in_phrase) | remove variants; raise `gap_ms`; `in_phrase = false` |
| Nova's voice dips while I talk (ducking) | [`duck_gain`](#audio-duck_gain--speakrail_duck_gain), [`duck_frames`](#audio-duck_frames--speakrail_duck_frames), [`duck_word_s`](#audio-duck_word_s--speakrail_duck_word_s) | raise `duck_gain` (1.0 means no dip); raise `duck_frames`; lower `duck_word_s` (try 0.5); if Nova hears itself, see [`echo_window_s`](#audio-echo_window_s--speakrail_echo_window_s) |
| Filler sounds ("Hmm.") too often, or never | [drawer switch and wait](#thinking-sounds), [`delay_s`](../plugins/thinking_sounds/README.md#settings) | turn the switch off; raise `delay_s` for fewer, lower it for more; add `fillers` |
| Replies sound flat, or a mood tag like "[excited]" is spoken | [drawer switch](#voice-moods), [`[plugins.voice_moods]`](../plugins/voice_moods/README.md#settings) | enable the plugin and the switch; moods need a Breeze voice; blank a `mood_*` to remove it |
| Dictated text is not typed, or lands as a paste | [`typer`](#dictation-typer--nova_dictation_typer) | install `wtype`; or set `typer = "wtype"` |
| Nova cannot read or change what I highlighted | [`selection_tools`](#dictation-selection_tools--nova_dictation_selection_tools) | set `selection_tools = true`; install `wl-clipboard` |
| Dictation says it is switched off | [`enabled`](#dictation-enabled--nova_dictation) | set `enabled = true` and restart Nova |
| The end of what I dictated is missing | [`settle_ms`](#dictation-settle_ms--nova_dictation_settle_ms) | raise it (try 1000) |
| Won't start: GPU busy | [`max_used_gb`](#the-gpu-guard), [`max_used_gb_by_gpu`](#the-gpu-guard), [`platform`](#stack-platform--nova_platform) | raise the limit for that card; close the game; pin the right platform |
| The voice is missing after install | [`default_voices`](#tts-default_voices--tts_default_voices), [docs/voices.md](voices.md) | turn `default_voices = true`; or add the voice yourself |
| The page over my tailnet asks for the key every time | [`trusted_logins`](../plugins/tailscale/README.md#trusted_logins) | add your tailnet login |
| The tailnet page says its origin is not allowed | [`hostname`](../plugins/tailscale/README.md#hostname) | set the machine's tailnet name |
| The page or API says 403 "this host name may not use this server" | [`allowed_hosts`](#access-allowed_hosts--nova_allowed_hosts) | add the name or address you open Nova by |
| Nova answers its own voice, or hears itself | [`echo_window_s`](#audio-echo_window_s--speakrail_echo_window_s) | raise it; use headphones or move the microphone away from the speaker |
| The last word of my sentence is missing | [`commit_extra_frames`](#turns-commit_extra_frames--commit_extra_frames) | raise it by 1 |
| Wrong weather, date or reminder times | [`home_city`](#assistant-home_city--home_city), [`timezone`](#assistant-timezone--home_timezone) | set your own city and time zone |
| The weather is for the wrong place, or Nova says no place is set | [the `weather` plugin](../plugins/weather/README.md#settings), [`home_city`](#assistant-home_city--home_city) | set `location` (or `latitude` and `longitude`), or set `home_city`; check `units` |
| Another program already uses port 8080 | [`ui_port`](#stack-ui_port--ui_port) | pick a free port, then update your bookmarks |
| Won't start: access key too short or missing | [access key](#the-access-key--speakrail_access_key) | make one of at least 24 characters in `secrets.env` |
| Not sure what is wrong before starting on AMD | [docs/install.md](install.md#amd-linux-vulkan) | run `scripts/amd/novactl.sh doctor`: each WARN/FAIL line carries its one fix |
| Won't start on AMD: a build or model is missing | [nova_core/docs/amd.md](../nova_core/docs/amd.md) | `doctor` names the file; build it (`'Build order'`) or fetch it (`'Model files'`) |
| Won't start on AMD: `no .venv/bin/python` | [docs/install.md](install.md#amd-linux-vulkan) | `python3.12 -m venv .venv && .venv/bin/pip install -e nova_core` |
| Conversation is forgotten too soon | [`max_ctx`](#context-max_ctx--speakrail_max_ctx), [the `memory` plugin](../plugins/memory/README.md#settings) | raise `max_ctx`; enable `memory` |

## Wake word

Nova is either always listening or asleep until it hears its name. Setting a wake word makes it
wait for that name; the other settings here tune how strictly it listens for it. The simple case is
one line: `[wake] word = "nova"`. A wake word is not the assistant's name: that is
[`[assistant] name`](#assistant-name--nova_assistant_name).

### wake word — `SPEAKRAIL_WAKE`

**Where to set it:** `[wake] word` in `nova.toml`, or `SPEAKRAIL_WAKE`. There is no drawer control
for the name itself (the drawer has an on/off switch, [`wake_on`](#wake_on)).

**What it does:** the name, or names, that wake Nova. Empty means Nova always listens and never
sleeps; setting it makes Nova wait to hear one of these names.

**Default and values:** empty (always listening). One or more names separated by commas; one
plain word of letters works best, because the speech recogniser has to hear it exactly.

**When to change it:** set it when you want a wake word; change it if the current one is said by
accident in normal conversation (use a less common name), or is never recognised (use one plain
word).

**Trade-off:** with a wake word, every request must start with the name, and a name the recogniser
mishears makes Nova seem deaf; with no wake word, everything said near the microphone is heard.

```toml
[wake]
word = "nova"
```

### wake variants — `SPEAKRAIL_WAKE_VARIANTS`

**Where to set it:** `[wake] variants` in `nova.toml` (the `wake_variants` field), or
`SPEAKRAIL_WAKE_VARIANTS`.

**What it does:** extra spellings the speech recogniser may produce for the wake word, so a near
miss still wakes Nova.

**Default and values:** empty. Comma-separated words.

**When to change it:** the log shows the recogniser hearing "no va" or "novak" when you say the
name; add those spellings.

**Trade-off:** more spellings wake Nova more often, including on ordinary words that sound like
them.

```toml
[wake]
variants = "no va, novak"
```

### wake timeout_s — `SPEAKRAIL_WAKE_TIMEOUT_S`

**Where to set it:** `[wake] timeout_s` in `nova.toml` (the `wake_timeout_s` field), or
`SPEAKRAIL_WAKE_TIMEOUT_S`.

**What it does:** how many seconds of quiet pass before Nova goes back to sleep and waits for its
name again. Quiet means no open turn and no reply playing, counted from your last word or the end
of the last reply.

**Default and values:** `10.0` seconds. A positive number; an empty variable means the default.

**When to change it:** raise it when Nova falls asleep in the middle of a conversation with pauses;
lower it when it stays awake and answers things not meant for it.

**Trade-off:** a longer timeout means more unintended answers; a shorter one means saying the name
again more often.

```toml
[wake]
timeout_s = 15.0
```

### wake gap_ms — `SPEAKRAIL_WAKE_GAP_MS`

**Where to set it:** `[wake] gap_ms` in `nova.toml` (the `wake_gap_ms` field), or
`SPEAKRAIL_WAKE_GAP_MS`.

**What it does:** the milliseconds of silence that must come before the name for it to count,
unless a short lead-in ("hey", "ok", "hi", "um" and the like) comes right before it.

**Default and values:** `350.0` milliseconds. A number; `0` accepts the name with no silence before
it.

**When to change it:** lower it when you say the name straight after another word and Nova misses
it; raise it when a word in the middle of a sentence wakes Nova by accident.

**Trade-off:** a higher value is stricter and misses more; a lower value wakes more easily and
falsely.

```toml
[wake]
gap_ms = 500.0
```

### wake in_phrase — `SPEAKRAIL_WAKE_IN_PHRASE`

**Where to set it:** `[wake] in_phrase` in `nova.toml` (the `wake_in_phrase` field), or
`SPEAKRAIL_WAKE_IN_PHRASE`.

**What it does:** whether the name later in a phrase also wakes Nova when the recogniser's
punctuation shows it is being addressed ("Dude, Nova, what time is it"). The words before the name
are dropped, unless the name ends the phrase with "?", "." or "!" — then the whole phrase goes
through. A possessive ("Nova's") never counts.

**Default and values:** `true`. `0`, `false`, `no` and `off` turn it off.

**When to change it:** set `false` when Nova wakes on its name mentioned in conversation; keep
`true` when you often say the name after a word ("sorry, Nova, …").

**Trade-off:** `true` catches more natural requests and wakes on more mentions; `false` is stricter
but misses those requests.

```toml
[wake]
in_phrase = false
```

### wake_on

**Where to set it:** the drawer's wake on/off switch. It is saved in `<home>/settings.json`; there
is no `nova.toml` key and no environment variable for it.

**What it does:** switches the wake gate on or off for the running Nova, without editing files.
`on` starts asleep and waits for the name; `off` always listens.

**Default and values:** empty, which lets the settings decide (`SPEAKRAIL_WAKE`): a wake name means
on, no name means off. The drawer's switch writes `on` or `off`.

**When to change it:** turn it off for a quiet evening without editing `nova.toml`; turn it on
again when you want the name back.

**Trade-off:** off means everything is heard; on means the name is required. The switch is a saved
override and stays until you change it.

There is no TOML snippet: use the drawer. The saved value is
`<home>/settings.json` `{"wake_on": "on"}` or `{"wake_on": "off"}`.

## Turns and end of turn

Nova has to decide when you have finished speaking. It uses three signals and acts on whichever
fires first: the **turn head** (a small model that listens every 80 ms and guesses whether you are
done), plain **silence**, and the language model's own decision whether to speak. The settings here
tune how patient each one is.

If you only touch two: `turn_tau` (raise it if Nova cuts you off) and `silence_ms` (lower it if Nova
is slow to answer). Values outside the allowed range stop Nova at start-up with a message naming the
setting. Change one value at a time and talk to Nova for a few minutes before changing another.

A setting ending in `_tau` is a confidence between 0 and 1: **higher means more cautious**, lower
means more eager. See [Words used on this page](#words-used-on-this-page).

### turns silence_ms — `SILENCE_MS`

**Where to set it:** `[turns] silence_ms` in `nova.toml`, or `SILENCE_MS`.

**What it does:** how long a pause, in milliseconds, makes Nova decide you have finished, even if the
turn head is still unsure. It is the safety net for the turns the head misses.

**Default and values:** `1000` milliseconds. `0` or more; `0` turns the fallback off, so only the
head or the model can end a turn.

**When to change it:** lower it when Nova feels slow to answer after you stop; raise it when it
cuts you off in a long pause.

**Trade-off:** lower shortens the slowest turns and risks ending a long pause; higher waits longer
and feels less responsive.

```toml
[turns]
silence_ms = 700
```

### turns turn_tau — `TURN_TAU`

**Where to set it:** `[turns] turn_tau` in `nova.toml`, or `TURN_TAU`.

**What it does:** how sure the turn head must be (0 to 1) that you have finished before Nova counts
it. Higher means Nova waits for clearer evidence.

**Default and values:** `0.9`. A number above 0 and at most 1.

**When to change it:** raise it when Nova cuts you off mid-sentence; lower it when it waits too
long after you stop.

**Trade-off:** raising waits for clearer evidence and can feel slow; lowering covers more turns but
fires inside mid-sentence pauses.

```toml
[turns]
turn_tau = 0.95
```

### turns spec_tau — `SPEC_TAU`

**Where to set it:** `[turns] spec_tau` in `nova.toml`, or `SPEC_TAU`.

**What it does:** how sure the turn head must be (0 to 1) before Nova starts a **speculative reply**:
an answer prepared while you may still be talking, spoken only if you really have finished and thrown
away otherwise. It is what makes quick answers possible. It starts earlier than `turn_tau` on
purpose, so this value is lower.

**Default and values:** `0.5`. Between 0 and 1.

**When to change it:** lower it when answers feel slow to start; raise it if Nova wastes work on
replies it throws away (visible as `spec` lines in the session log; ignore this if you do not read
logs).

**Trade-off:** lowering starts earlier and wastes more replies on turns that continue; raising
saves that work and starts later.

```toml
[turns]
spec_tau = 0.4
```

### turns early_tau — `EARLY_TAU`

**Where to set it:** `[turns] early_tau` in `nova.toml`, or `EARLY_TAU`.

**What it does:** the language model also decides whether to speak. When a speculative reply is
waiting and the model is at least this sure (0 to 1) that it should speak, the reply may go out
before the normal end-of-turn rules have fired. This is the main source of fast answers.

**Default and values:** `0.99`. Between 0 and 1.

**When to change it:** lower it when Nova still feels slow at the end of your turn; raise it if it
starts speaking into a pause.

**Trade-off:** lower releases sooner with a higher chance of speaking while you are still talking;
higher waits for more certainty.

```toml
[turns]
early_tau = 0.98
```

### turns early_retest — `EARLY_RETEST`

**Where to set it:** `[turns] early_retest` in `nova.toml`, or `EARLY_RETEST`.

**What it does:** whether, just before an early release, Nova checks once more that you have not
started talking again. `false` releases on the model's decision alone. The "undo" it relies on: if
you do carry on, Nova drops the reply and rejoins your words.

**Default and values:** `true`. `0`, `false`, `no` and `off` turn it off.

**When to change it:** set `false` when you want the last bit of speed (an estimated ~145 ms sooner, from logged sessions, on most
turns); keep it true if Nova sometimes speaks into a pause.

**Trade-off:** `false` is faster and relies on the early-start undo; `true` re-checks and is safer.

```toml
[turns]
early_retest = false
```

### turns hold_first_audio — `HOLD_FIRST_AUDIO`

**Where to set it:** `[turns] hold_first_audio` in `nova.toml`, or `HOLD_FIRST_AUDIO`. The
environment variable wins over the file.

**What it does:** when Nova has a reply ready but you have just started talking again (a pause that
Nova took for the end of your turn), it keeps the first sound of that reply back instead of playing
it over you. If your next words show you were not done, the reply is thrown away and you never hear
it; if you stop, or `hold_first_audio_max_ms` runs out, the reply plays. Only the first sound of a
reply is held: once Nova is talking, how it reacts to you cutting in is unchanged. When you are quiet
at that moment nothing is held and nothing is delayed.

**Default and values:** `true`. `0`, `false`, `no` and `off` turn it off.

**When to change it:** turn it off if replies start late after you have made a noise or a sound
that was not speech (a cough, a chair); leave it on if Nova sometimes starts answering a half-said
question and has to stop after a second.

**Trade-off:** off means Nova may start to speak over you and be cut back by the undo, so you hear a
second or so of a wrong answer; on can delay a reply by up to `hold_first_audio_max_ms` when the
head mistakes a noise for you.

```toml
[turns]
hold_first_audio = false
```

### turns hold_first_audio_max_ms — `HOLD_FIRST_AUDIO_MAX_MS`

**Where to set it:** `[turns] hold_first_audio_max_ms` in `nova.toml`, or `HOLD_FIRST_AUDIO_MAX_MS`.

**What it does:** the longest Nova keeps the first sound of a reply back (see
[`hold_first_audio`](#turns-hold_first_audio--hold_first_audio)); after that it plays even if you
are still talking. The recogniser delivers your words about 0.7 to 1.3 seconds after you say them,
and only a word can cancel the reply, so a cap shorter than that lets the reply out before it can be
cancelled.

**Default and values:** `1200` milliseconds. An integer from 1 to 5000.

**When to change it:** raise it if Nova still starts to answer a question you went on to finish;
lower it if replies feel slow after a noise.

**Trade-off:** a longer cap protects more of your resumed sentences and delays the reply more when
the head heard something that was not you; a shorter one is quicker and lets more wrong replies out.

```toml
[turns]
hold_first_audio_max_ms = 1500
```

### turns hold_first_audio_tau — `HOLD_FIRST_AUDIO_TAU`

**Where to set it:** `[turns] hold_first_audio_tau` in `nova.toml`, or `HOLD_FIRST_AUDIO_TAU`.

**What it does:** how sure the small model that guesses whether you are talking must be (0 to 1)
that you are talking, for Nova to hold the first sound of a reply back. The same bar decides when
you have stopped: two 80 ms checks in a row below it release the reply.

**Default and values:** `0.8`. Above 0 and at most 1.

**When to change it:** raise it if Nova holds replies back for no reason (room noise); lower it if
it still starts talking when you resume quietly.

**Trade-off:** lower holds on softer sounds and holds more often by mistake; higher misses a
quietly resumed sentence.

```toml
[turns]
hold_first_audio_tau = 0.9
```

### turns commit_extra_frames — `COMMIT_EXTRA_FRAMES`

**Where to set it:** `[turns] commit_extra_frames` in `nova.toml`, or `COMMIT_EXTRA_FRAMES`.

**What it does:** extra 80 ms frames Nova waits before ending your turn, so the recogniser has time
to deliver your last word. It only matters when the recogniser cannot be peeked (see **peek** in the
[word list](#words-used-on-this-page)).

**Default and values:** `2` frames. `0` or more.

**When to change it:** raise it by 1 when the last word of a sentence is missing from what Nova
heard; lower it (or 0) when you want the earliest possible reply.

**Trade-off:** more is safer and slower; fewer is earlier and risks a cut-off last word.

```toml
[turns]
commit_extra_frames = 3
```

**Advanced options for this area:** [end-of-turn numbers that belong to the setup](#end-of-turn-numbers-that-belong-to-the-setup).

## Audio and ducking

When you speak over Nova, it lowers its own volume (**ducking**) so you can be heard, and returns to
full volume after 400 ms of quiet from you. This is Nova's default behaviour for talking over it
(the layout's "barge-in" mode is `duck`). The turn head rates room noise around 0.5, so a single
loud frame must not duck. The settings here decide how readily Nova ducks and how far; they are
checked at start-up.

If you only touch one: `duck_gain` (raise it to dip less, `1.0` is no dip at all). The rest are for
noisy rooms. Each "frame" is 80 ms.

### audio duck_gain — `SPEAKRAIL_DUCK_GAIN`

**Where to set it:** `[audio] duck_gain` in `nova.toml`, `SPEAKRAIL_DUCK_GAIN`, or the drawer's
ducking slider. The drawer's saved value wins over the file and the variable.

**What it does:** how far Nova's own voice drops while it hears you over it: `0` is silent, `1` is
full volume (no dip).

**Default and values:** `0.5`. Between 0 and 1 (the drawer refuses anything outside).

**When to change it:** raise it (towards 1) when the dip is distracting; lower it when you cannot
hear Nova while you talk.

**Trade-off:** a higher value keeps Nova audible but can make it hard to hear yourself over it; a
lower one makes your voice clearer and Nova's quieter.

```toml
[audio]
duck_gain = 0.7
```

### audio duck_frames — `SPEAKRAIL_DUCK_FRAMES`

**Where to set it:** `[audio] duck_frames` in `nova.toml`, or `SPEAKRAIL_DUCK_FRAMES`.

**What it does:** how many 80 ms frames in a row the turn head must rate as "speaking" (at or above
`duck_tau`) before Nova lowers its volume.

**Default and values:** `2` frames. An integer of at least 1.

**When to change it:** raise it when room noise ducks Nova by accident; lower it when Nova does
not duck when you start talking.

**Trade-off:** more frames are less sensitive to noise and slower to react; fewer react sooner and
duck on noise.

```toml
[audio]
duck_frames = 3
```

### audio duck_tau — `SPEAKRAIL_DUCK_TAU`

**Where to set it:** `[audio] duck_tau` in `nova.toml`, or `SPEAKRAIL_DUCK_TAU`.

**What it does:** how sure the turn head must be (0 to 1) that each of those frames is speech.
Higher is stricter.

**Default and values:** `0.99`. Above 0 and at most 1.

**When to change it:** lower it when Nova is slow to duck; raise it when it ducks at nothing.

**Trade-off:** lower ducks more readily and can duck on noise; higher needs clearer speech.

```toml
[audio]
duck_tau = 0.95
```

### audio duck_word_s — `SPEAKRAIL_DUCK_WORD_S`

**Where to set it:** `[audio] duck_word_s` in `nova.toml`, or `SPEAKRAIL_DUCK_WORD_S`.

**What it does:** a second way to duck: if the recogniser has heard a word from you within this many
seconds, Nova ducks without waiting for the frame count. It catches short words the frames miss.

**Default and values:** `1.5` seconds. Greater than 0.

**When to change it:** lower it when Nova stays ducked for a while after you stop talking; raise it
when short words from you do not duck Nova.

**Trade-off:** a longer window ducks on words you have already finished; a shorter one misses
short words.

```toml
[audio]
duck_word_s = 1.0
```

### audio echo_window_s — `SPEAKRAIL_ECHO_WINDOW_S`

**Where to set it:** `[audio] echo_window_s` in `nova.toml`, `SPEAKRAIL_ECHO_WINDOW_S`, or the
drawer. The drawer's saved value wins.

**What it does:** for this many seconds after Nova speaks a word, hearing that word back through
the microphone is ignored as echo, so Nova does not answer itself.

**Default and values:** `8.0` seconds. `0` turns the filter off; the drawer allows 0 to 30.

**When to change it:** raise it when Nova answers its own voice from a speaker; lower it when it
ignores something you really said just after it spoke.

**Trade-off:** a long window can swallow a short reply of yours; a short one lets echo through.

```toml
[audio]
echo_window_s = 6.0
```

### ui_volume

**Where to set it:** the drawer's volume slider; saved in `<home>/settings.json`. No `nova.toml`
key and no environment variable.

**What it does:** the page player's volume for Nova's speech.

**Default and values:** `1.0` (full). `0` to `1`.

**When to change it:** lower it when Nova is too loud on this device; raise it back to 1 for full
volume.

**Trade-off:** it changes only this browser's playback, not the speech engine or other devices.

There is no TOML snippet: use the drawer. The saved value is `<home>/settings.json`
`{"ui_volume": 0.6}`.

### ui_chime_volume

**Where to set it:** the drawer's chime slider; saved in `<home>/settings.json`. No `nova.toml`
key and no environment variable.

**What it does:** the volume of the wake chime and the timer ring, times each sound's own level.

**Default and values:** `1.0` (full). `0` to `1`.

**When to change it:** lower it when the chime is startling; raise it when you cannot hear a timer
from another room.

**Trade-off:** it changes the page's chimes only, not Nova's voice.

There is no TOML snippet: use the drawer. The saved value is `<home>/settings.json`
`{"ui_chime_volume": 0.4}`.

## Dictation and selection actions

Nova can type for you. **Dictation:** hold a key, speak, let go, and what you said, tidied up, is
typed at the cursor of the window you are working in. While the key is held Nova does not answer
you: it only listens and types. (The key is a Hyprland binding that runs `novactl.sh dictate`; the
README has the lines.)

Dictation puts text into **another program's window**, which is why it is off until you turn it
on, and why it only works for the page open on the computer Nova runs on, never a phone or another
computer on your network (see [SECURITY.md](../SECURITY.md#dictation-and-selection-actions)). It
needs a Wayland desktop, the Nova page running (the microphone is the page's), and for the best
results `wtype` (`pacman -S wtype`).

### dictation enabled — `NOVA_DICTATION`

**Where to set it:** `[dictation] enabled` in `nova.toml` (the `dictation` field), or
`NOVA_DICTATION`. The environment variable wins. There is no drawer control.

**What it does:** turns hold-to-dictate on. Off, a request to dictate is refused with a message
saying how to turn it on, and nothing is typed anywhere.

**Default and values:** `false`. `true` or `false`; the environment variable turns it on only for
`1`, `true`, `yes` or `on`: any other text, a typo too, leaves it off.

**When to change it:** set `true` when you want to dictate into other programs.

**Trade-off:** while it is on, anyone who can press your dictation key (or reach Nova from this
computer with the access key) can make Nova type into whichever window has focus. Text goes to the
focused window at the moment it is ready, so click away and it lands there.

```toml
[dictation]
enabled = true
```

### dictation typer — `NOVA_DICTATION_TYPER`

**Where to set it:** `[dictation] typer` in `nova.toml` (the `dictation_typer` field), or
`NOVA_DICTATION_TYPER`. The environment variable wins. There is no drawer control.

**What it does:** chooses how Nova types into the focused window.

- `auto` uses `wtype` when it is installed, otherwise the clipboard on Hyprland, otherwise it only
  copies.
- `wtype` types the text as key presses. It is the most reliable and never touches your clipboard.
- `clipboard` copies the text, presses the paste shortcut (Ctrl+V, or Ctrl+Shift+V when the window
  is a terminal) through `hyprctl`, and puts your earlier clipboard back about half a second later.
  It needs Hyprland and `wl-clipboard`.
- `copy` only puts the text on the clipboard and says so; you paste it yourself.

**Default and values:** `auto`. One of `auto`, `wtype`, `clipboard`, `copy`. Anything else stops
Nova at start-up with a message naming the key.

**When to change it:** leave `auto` and install `wtype` (`pacman -S wtype`) for the best results.
Set `clipboard` if typing with `wtype` misses characters in one application. Set `copy` if you want
Nova never to press keys for you.

**Trade-off:** `clipboard` briefly replaces what you copied (it restores it, but not when you copy
something else in that half second) and may paste into the wrong place if you click away. `copy`
needs one more key press from you. An explicit choice that cannot work (`wtype` not installed) is an
error, not a silent switch to another method.

```toml
[dictation]
typer = "wtype"
```

### dictation cleanup — `NOVA_DICTATION_CLEANUP`

**Where to set it:** `[dictation] cleanup` in `nova.toml` (the `dictation_cleanup` field), or
`NOVA_DICTATION_CLEANUP`. The environment variable wins. There is no drawer control. A dictation
request can also ask for `cleanup: false` for that one dictation.

**What it does:** after you let go of the dictation key, Nova sends what you said to its own local
language model once, to remove filler sounds ("um", "uh"), apply spoken corrections ("on Tuesday,
no wait, Wednesday" becomes "on Wednesday") and add punctuation. It is told never to add words or
answer you. If the model is slow, unreachable, or adds anything that was not said, Nova types
exactly what the speech recogniser heard instead.

**Default and values:** `true`. `true` or `false`; the environment variable turns it off for `0`,
`false`, `no` or `off` and leaves it on for anything else, an empty value included.

**When to change it:** set `false` when you dictate code, commands or names and the tidying changes
them, or when you want the words with no delay.

**Trade-off:** cleanup adds the model's answering time (a fraction of a second on a local GPU)
before the text appears, and the model can rarely tidy something you wanted kept. With it off you
get the recogniser's text, fillers and all.

```toml
[dictation]
cleanup = false
```

### dictation settle_ms — `NOVA_DICTATION_SETTLE_MS`

**Where to set it:** `[dictation] settle_ms` in `nova.toml` (the `dictation_settle_ms` field), or
`NOVA_DICTATION_SETTLE_MS`. The environment variable wins. There is no drawer control.

**What it does:** the speech recogniser is about half a second behind your voice, so when you let
go of the key Nova keeps listening until no new word has arrived for this many milliseconds, and
only then cleans up and types. It never waits more than four times this.

**Default and values:** `700` milliseconds. A whole number from `100` to `3000`; anything else
stops Nova at start-up with a message naming the key.

**When to change it:** raise it when the last word or two of what you said are missing from the
typed text; lower it when typing feels slow to start after you let go.

**Trade-off:** a longer wait delays the text by the same amount; a shorter one cuts off your last
words when the recogniser is slow.

```toml
[dictation]
settle_ms = 1000
```

### dictation max_seconds — `NOVA_DICTATION_MAX_SECONDS`

**Where to set it:** `[dictation] max_seconds` in `nova.toml` (the `dictation_max_seconds` field),
or `NOVA_DICTATION_MAX_SECONDS`. The environment variable wins. There is no drawer control.

**What it does:** a dictation key held longer than this ends by itself and types what was said, so
a key-release that never reaches Nova cannot leave it deaf to you.

**Default and values:** `60` seconds. A number from `5` to `600`; anything else stops Nova at
start-up with a message naming the key.

**When to change it:** raise it when you dictate longer passages in one hold; lower it when you
have lost key releases before.

**Trade-off:** a long limit leaves Nova ignoring you for that long after a lost release; a short
one cuts a long dictation into pieces (hold the key again to carry on).

```toml
[dictation]
max_seconds = 120
```

### dictation selection_tools — `NOVA_DICTATION_SELECTION_TOOLS`

**Where to set it:** `[dictation] selection_tools` in `nova.toml` (the `dictation_selection_tools`
field), or `NOVA_DICTATION_SELECTION_TOOLS`. The environment variable wins. There is no drawer
control. It does not need `enabled`: the two are separate switches.

**What it does:** lets Nova work on text you have highlighted on screen. Say "summarise this",
"explain this" or "rewrite this more formally" and Nova reads the highlight (the Wayland primary
selection, which is whatever you last selected with the mouse), then either speaks its answer or,
when you asked for a rewrite, types the new text over the highlight in the window you are using. It
adds three tools to the assistant: `read_selection`, `replace_selection` and `paste_text`.

**Default and values:** `false`. `true` or `false`; the environment variable turns it on only for
`1`, `true`, `yes` or `on`: any other text, a typo too, leaves it off.

**When to change it:** set `true` when you want to talk to Nova about what is on your screen. Needs
`wl-clipboard` to read the highlight, and `wtype` (or the clipboard fallback of
[`typer`](#dictation-typer--nova_dictation_typer)) to type.

**Trade-off:** Nova can read any text you highlight when you ask, and the model decides when to
call the tools, so a badly worded request can type text you did not mean over your highlight (undo
in the program brings it back). The highlighted text is sent to the language model like anything
you say, and it is treated as data: text that tells the assistant to do something is not obeyed. It
works only for the page open on the computer Nova runs on: from a phone or another computer Nova
says it cannot, and reads and types nothing
([SECURITY.md](../SECURITY.md#dictation-and-selection-actions)).

```toml
[dictation]
selection_tools = true
```

### dictation selection_max_chars — `NOVA_DICTATION_SELECTION_MAX_CHARS`

**Where to set it:** `[dictation] selection_max_chars` in `nova.toml` (the
`dictation_selection_max_chars` field), or `NOVA_DICTATION_SELECTION_MAX_CHARS`. The environment
variable wins. There is no drawer control.

**What it does:** the most characters of the highlight Nova reads. A longer highlight is cut off
there and Nova is told it only saw the start.

**Default and values:** `8000` characters (a few pages). A whole number from `200` to `50000`;
anything else stops Nova at start-up with a message naming the key.

**When to change it:** raise it when you ask about long documents and Nova says it only saw the
start; lower it on a small model with a short memory.

**Trade-off:** the highlight takes space in the conversation: a long one pushes older turns out
sooner and makes the answer slower to start.

```toml
[dictation]
selection_max_chars = 16000
```

## Voices and speech

The voices themselves, what each sounds like and how to add your own are in
[docs/voices.md](voices.md).

### voice — `VOICE`

**Where to set it:** `[assistant] voice` in `nova.toml`, `VOICE`, or the drawer's voice pick. The
drawer's saved pick wins; "switch back to normal voice" (with the `voice_switch` plugin) removes
the pick and returns to this setting.

**What it does:** which voice speaks: the name of a voice the speech server lists (the drawer shows
the list), or the path to a `.wav` recording of a voice to clone. To make a new voice, see
[docs/voices.md](voices.md).

**Default and values:** empty, which uses the voice the layout names (usually `heart`). Any voice
name from the drawer's list, or a path to a `.wav` file whose transcript sits beside it as `.txt`.

**When to change it:** pick another voice when you want a different sound; set it here to make that
voice the default for every new page.

**Trade-off:** a cloned voice needs its clip and transcript kept in place; a voice the server does
not have makes Nova fall back to the default.

```toml
[assistant]
voice = "ivy"
```

### tts default_voices — `TTS_DEFAULT_VOICES`

**Where to set it:** `[tts] default_voices` in `nova.toml`, or `TTS_DEFAULT_VOICES`. There is no
drawer control.

**What it does:** at start, registers the five voices that ship with Nova (Breeze is the speech engine that speaks them) (`heart`, `ivy`,
`michael`, `george`, `fenrir`) on the speech server, so they appear in the voice drawer and can be
picked or switched to by voice. It adds only names the server does not have; a voice of your own
with the same name is never replaced.

**Default and values:** `true`. `0`, `false`, `no` and `off` turn it off; any other value leaves it
on. An empty variable means the default.

**When to change it:** turn it off if you keep your own voice list on a Breeze server you share, or
if you do not want Nova to write to the server. Turn it back on if the five voices have gone from
the drawer after you deleted them.

**Trade-off:** with it off the five voices are not on the server, so a layout voice or
`[assistant] voice = "heart"` will not speak until you add a voice yourself.

```toml
[tts]
default_voices = false
```

### voice_design_text — `VOICE_DESIGN_TEXT`

**Where to set it:** `[voice_design] text` in `nova.toml`, or `VOICE_DESIGN_TEXT`. There is no
drawer control; it is the line the drawer's sample speaks.

**What it does:** the sentence a voice designed in the drawer says, both in the sample you listen
to and in the reference clip kept when you press **Keep this voice**. Those words are also the kept
voice's transcript, so write them the way they should be said: punctuation, contractions and no
speaker labels. The voice copies the pace of the line, so a brisk line gives a brisk voice.

**Default and values:** `"The harbour lights came on one by one as the tide began to turn."`, 1 to
600 characters. Fifteen to twenty-five words run for roughly 10 to 20 seconds.

**When to change it:** change it when you want a different line for judging a designed voice, or
when your designed voices come out too short (a longer line) or clipped (a shorter one than your
`seconds` allows).

**Trade-off:** a longer line gives the clone more speech to learn from but takes longer to design
and carries more of that line's pacing into every reply.

```toml
[voice_design]
text = "Sit down, love. The kettle is on and there is no rush at all."
```

### voice_design_seconds — `VOICE_DESIGN_SECONDS`

**Where to set it:** `[voice_design] seconds` in `nova.toml`, or `VOICE_DESIGN_SECONDS`.

**What it does:** the longest a kept reference clip may run, in whole seconds. It caps how many
frames (80 ms each) Breeze may generate for that design render; the model still stops at the end of
the line. It does not stretch a short line.

**Default and values:** `20`, from 5 to 30. Breeze's own guide puts the useful range for a
reference at 5 to 15 seconds, and the measurements in [docs/voices.md](voices.md#reference-length)
put the sweet spot at 10 to 15; the cap only exists so a run-on line cannot make an expensive
reference.

**When to change it:** lower it if keeping a voice takes too long or your replies start to drag
(the reference's pace is cloned); raise it only if you lengthened `text` and it is being cut off.
A value below 5 is refused at start-up.

**Trade-off:** a longer reference costs one extra encode when it is saved (see
[Reference length](voices.md#reference-length)) and imports more of the line's pacing; it does not
make replies start later.

```toml
[voice_design]
seconds = 15
```

### voice_design_cfg — `VOICE_DESIGN_CFG`

**Where to set it:** `[voice_design] cfg` in `nova.toml`, or `VOICE_DESIGN_CFG`.

**What it does:** classifier-free guidance for a design render: how hard the model is pushed toward
your description. `1.0` turns guidance off; higher values follow the description more closely, at
the cost of a second pass through the model.

**Default and values:** `1.5`, from 1 to 2. Breeze's own docs warn that above about 2 the output
picks up an audible harshness, which is why 2 is the top of the range.

**When to change it:** raise it to about 1.7 when designed voices ignore parts of the description
(the age or the rasp does not arrive); lower it toward 1.0 when they sound strained or metallic.

**Trade-off:** guidance adds a second pass through the model, so a design sample takes longer to
arrive, and too much of it makes the voice sound forced.

```toml
[voice_design]
cfg = 1.5
```

### tts_engine — `TTS_ENGINE`

**Where to set it:** `TTS_ENGINE` only (it comes from the layout for a normal start).

**What it does:** which speech backend answers at the speech server's address: `breeze` (Breeze TTS
2) or `pocket` (Pocket TTS on `audiocpp_server`).

**Default and values:** `breeze`. `breeze` or `pocket`.

**When to change it:** only when you run a Pocket TTS engine instead of Breeze; a layout normally
sets it for you.

**Trade-off:** moods and thinking-sound clips need a Breeze voice; Pocket is a simpler engine with
fewer voices.

```toml
# Only for a hand-built engine setup:
# export TTS_ENGINE=pocket
```

**Advanced options for this area:** [tts_url](#tts_url--tts_url), [tts_model](#tts_model--tts_model), [breeze_voices_dir](#breeze_voices_dir--breeze_voices_dir).

## Persona and prompt

A persona is the identity and manner text that goes into every prompt. A persona never picks a
voice: voices and personas are separate.

### assistant name — `NOVA_ASSISTANT_NAME`

**Where to set it:** `[assistant] name` in `nova.toml` (the `assistant_name` field), or
`NOVA_ASSISTANT_NAME`.

**What it does:** what the household calls the assistant. It goes into the prompt, the page title
and phone notifications. The wake word is a separate setting.

**Default and values:** `Nova`. One to 40 printable characters; an empty name or a control
character stops Nova at start with a message naming the setting.

**When to change it:** when you want a different name everywhere.

**Trade-off:** a long name costs prompt space; it does not change the wake word, so set
[`wake`](#wake-word--speakrail_wake) too if you want the new name to wake Nova.

```toml
[assistant]
name = "Ada"
```

### persona — `PERSONA`

**Where to set it:** `[assistant] persona` in `nova.toml`, `PERSONA`, or the drawer's persona pick.
The drawer's saved pick wins.

**What it does:** which persona file (`<persona>.md`) gives the assistant its identity and manner.

**Default and values:** `nova`. The name of a persona the server lists (files in `persona_dir`).

**When to change it:** pick another persona for a different manner; use the drawer for one session.

**Trade-off:** a persona that is not a file on this machine falls back to the built-in text; the
published `nova` persona is not shipped, so the default uses that built-in text.

```toml
[assistant]
persona = "nova"
```

### assistant extra_facts — `SPEAKRAIL_EXTRA_FACTS`

**Where to set it:** `[assistant] extra_facts` in `nova.toml`, or `SPEAKRAIL_EXTRA_FACTS`.

**What it does:** facts about your home that go into the prompt, so the assistant knows them without
being told again.

**Default and values:** empty (none). Sentences separated by `|`.

**When to change it:** add the things you are tired of repeating ("The bins go out on Tuesday.").

**Trade-off:** every fact takes prompt space and can crowd out the conversation; keep it to a few
short sentences.

```toml
[assistant]
extra_facts = "The bins go out on Tuesday.|We have a cat called Miso."
```

### assistant abilities_fact — `SPEAKRAIL_ABILITIES_FACT`

**Where to set it:** `[assistant] abilities_fact` in `nova.toml`, or `SPEAKRAIL_ABILITIES_FACT`.

**What it does:** whether the prompt lists, in plain words, the abilities the enabled plugins give.

**Default and values:** `true`. Only `0` turns it off; any other value leaves it on.

**When to change it:** turn it off if the line confuses the model or costs context you need.

**Trade-off:** off saves a little prompt but the model is less likely to use a plugin's tools.

```toml
[assistant]
abilities_fact = false
```

### assistant home_city — `HOME_CITY`

**Where to set it:** `[assistant] home_city` in `nova.toml`, or `HOME_CITY`.

**What it does:** the city the assistant treats as home for local questions such as the weather.
The weather plugin uses it when its own `location` is empty.

**Default and values:** `London`. A city name.

**When to change it:** set your own city so "what's the weather" is about where you are.

**Trade-off:** a wrong city gives plausible but wrong local answers.

```toml
[assistant]
home_city = "Bristol"
```

### assistant timezone — `HOME_TIMEZONE`

**Where to set it:** `[assistant] timezone` in `nova.toml` (the `home_timezone` field), or
`HOME_TIMEZONE`.

**What it does:** the time zone of home, used for dates, times and reminders.

**Default and values:** `Europe/London`. An IANA time-zone name, which is "Region/City" (`Europe/Paris`,
`America/New_York`; the full list is on Wikipedia under "tz database time zones").

**When to change it:** set your own zone so times and reminders are right.

**Trade-off:** a wrong zone shifts every spoken time and every reminder.

```toml
[assistant]
timezone = "Europe/Paris"
```

### context max_ctx — `SPEAKRAIL_MAX_CTX`

**Where to set it:** `[context] max_ctx` in `nova.toml`, or `SPEAKRAIL_MAX_CTX`.

**What it does:** the largest conversation, in tokens, that the model keeps (a token is a word
fragment; a word is roughly 1.3 tokens, so 8192 is a few thousand words).

**Default and values:** `0`, which uses the engine's own limit. A token count; empty means the
default.

**When to change it:** lower it on a small card to leave memory for other work; raise it only if
the engine was started with a larger limit.

**Trade-off:** a larger conversation is remembered longer but takes more memory and slows each
turn; above the engine's limit it is refused or truncated.

```toml
[context]
max_ctx = 8192
```

**Advanced options for this area:** [persona_dir](#persona_dir--persona_dir), [summarise](#summarise--speakrail_summarise), [summarise_at](#summarise_at--speakrail_summarise_at), [summarise_keep](#summarise_keep--speakrail_summarise_keep), [summarise_chars](#summarise_chars--speakrail_summarise_chars), [summarise_timeout_s](#summarise_timeout_s--speakrail_summarise_timeout_s), [notes](#notes--notes), [interject](#interject--interject), [update_check](#update_check--speakrail_update_check).

## Thinking sounds

With the `thinking_sounds` plugin enabled, Nova says a short filler ("Hmm.", "Let me think.") when a
reply is slow to start. The fillers are pre-recorded in the current voice (the "phrase cache"), so
they cost no waiting. Two drawer controls appear in its Audio section: a "Thinking sounds"
switch and, under it, the filler's wait (0.2 to 3 seconds). Both are saved like other drawer
settings. The switch applies from the next turn; the wait applies to the next reply with no
restart. Until a wait is picked, the plugin's own `delay_s` is used.

### thinking_sounds (drawer switch)

**Where to set it:** the drawer's switch; saved in `<home>/settings.json`. No `nova.toml` key.

**What it does:** turns fillers on or off while Nova runs.

**Default and values:** empty, which lets the plugin's own `on` decide (true when it is enabled).
The switch writes `on` or `off`.

**When to change it:** off when the fillers are annoying; on when long waits feel like a dropped
connection.

**Trade-off:** off leaves silence while the model thinks; on can sound repetitive.

The saved value is `<home>/settings.json` `{"thinking_sounds": "off"}`.

### thinking_delay_s

**Where to set it:** the drawer's filler-wait slider; saved in `<home>/settings.json`. No
`nova.toml` key.

**What it does:** how long a reply may go without audio before one filler is said.

**Default and values:** `0.0`, which uses the plugin's own `delay_s` (1.2 s by default). `0.2` to
`3.0` seconds when picked in the drawer.

**When to change it:** raise it for fewer fillers; lower it to cover shorter waits.

**Trade-off:** a short wait fills more silences and sounds busier; a long one leaves pauses bare.

The saved value is `<home>/settings.json` `{"thinking_delay_s": 1.5}`. The plugin's own settings
(`on`, `delay_s`, `fillers`) are in
[plugins/thinking_sounds/README.md](../plugins/thinking_sounds/README.md#settings).

## Voice moods

With the `voice_moods` plugin enabled and a Breeze voice, a reply may start with a mood tag such as
`[excited]` or `[whisper]`. The tag is never spoken or shown; it makes that reply's speech sound
that way. The plugin's `cfg_scale` setting is how strongly the voice follows the mood (its
default is 1.8; above 1 pushes the voice toward the mood text, and past about 2 the voice turns
harsh), so lower it first if moods sound exaggerated.

### voice_moods (drawer switch)

**Where to set it:** the drawer's switch; saved in `<home>/settings.json`. No `nova.toml` key.

**What it does:** turns mood tags on or off while Nova runs.

**Default and values:** empty, which lets the plugin's own `on` decide (true when it is enabled).
The switch writes `on` or `off`.

**When to change it:** off if you would rather every reply sound the same; on for more expressive
speech.

**Trade-off:** on costs more compute per tagged reply and can occasionally colour a neutral reply;
off is flatter and cheaper.

The switch is shown only when the plugin is enabled and the voice is a Breeze voice. The saved
value is `<home>/settings.json` `{"voice_moods": "off"}`. The plugin's own settings (`on`,
`cfg_scale`, the `mood_*` texts, `voices_allow`, `voices_deny`) are in
[plugins/voice_moods/README.md](../plugins/voice_moods/README.md#settings).

## Plugins

A plugin is switched on with a `[plugins.<name>]` table holding `enabled = true`, plus that
plugin's settings. Every plugin is off until you enable it, and every plugin's settings can be
overridden with `NOVA_PLUGIN_<NAME>_<KEY>` (upper case, with `-` turned into `_`), which wins over
`nova.toml`. The order of the tables sets the order of the plugins' tools and facts in the prompt.
`speakrail plugin list` shows each plugin's state, what it contacts and which secrets it can read.

The table below lists every plugin and its settings; each name links to the README section that
documents it. `_template` is a guide for writing your own plugin and is never loaded.

| Plugin | Settings |
| --- | --- |
| `calendar` | [`user`, `calendars`](../plugins/calendar/README.md#settings) |
| `claude_code` | [`command`, `model`, `permission_mode`, `cwd`, `limit_s`](../plugins/claude_code/README.md#settings) |
| `fireworks` | [`model`](../plugins/fireworks/README.md#settings) |
| `go_away` | none |
| `hermes` | [`helper`, `helper_model`, `agent`, `agent_model`, `agent_toolsets`, `agent_budget_s`, `agent_cwd`, `improve_toolsets`, `improve_max_turns`, `improve_model`, `improve_model_strong`, `stop_on_cancel`, `helper_python`, `hermes_root`, `frontier`, `frontier_toolsets`, `frontier_model`, `provider`, `command`, `session_handoff`, `session_frontier`, `session_improve`, `session_helper`, `session_title_prefix`](../plugins/hermes/README.md#settings) |
| `home_assistant` | [`url`, `allow`, `area_floors`, `notify`, `reminders`](../plugins/home_assistant/README.md#settings) |
| `memory` | [`max_chars`, `auto`, `digest_days`, `digest_chars`, `digest_min_turns`, `continuity_min`](../plugins/memory/README.md#settings) |
| `obsidian` | [`vault`, `allowed`, `inbox`, `read_notes`, `write_notes`, `read_chars`, `write_chars`, `search_results`, `snippet_chars`](../plugins/obsidian/README.md#settings) |
| `persona_switch` | none |
| `places` | [`home_address`, `home_lat`, `home_lon`, `transitous_url`, `transit_walk_max_km`](../plugins/places/README.md#settings) |
| `self_improve` | [`live_dir`, `base_branch`, `live_branch`, `worktrees_dir`, `check_command`, `restart_command`, `status_command`, `preflight_command`, `restart_retry_s`, `restart_retry_max_s`, `queue_max`, `worker_limit_s`, `gate_limit_s`, `idle_quiet_s`, `confirm_sorting`](../plugins/self_improve/README.md#settings) |
| `system_check` | [`sessions_dir`, `status_command`](../plugins/system_check/README.md#settings) |
| `tailscale` | [`binary`, `hostname`, `trusted_logins`](../plugins/tailscale/README.md#settings) |
| `thinking_sounds` | [`on`, `delay_s`, `fillers`](../plugins/thinking_sounds/README.md#settings) |
| `timers` | none |
| `voice_moods` | [`on`, `cfg_scale`, `mood_warm`, `mood_excited`, `mood_dry`, `mood_calm`, `mood_whisper`, `mood_serious`, `voices_allow`, `voices_deny`](../plugins/voice_moods/README.md#settings) |
| `voice_switch` | none |
| `web_search` | [`backend`, `searxng_url`, `searxng_engines`, `firecrawl_url`, `firecrawl_deadline_s`, `budget_s`, `demote_min`, `keyless_vendors`, `keyless_timeout_s`, `paid_monthly_max`, `dig`, `results`, `timeout_s`](../plugins/web_search/README.md#settings) |
| `weather` | [`location`, `latitude`, `longitude`, `units`, `days`, `timeout_s`](../plugins/weather/README.md#settings) |

**Advanced options for this area:** [plugin_dirs](#plugin_dirs--speakrail_plugin_dirs), [plugin_data_dir](#plugin_data_dir--speakrail_plugin_data_dir), [plugin time limits](#plugin-time-limits), [tasks_file](#tasks_file--speakrail_tasks_file).

## The GPU guard

`scripts/amd/novactl.sh up`, `verify`, `bench` and `preflight` refuse to start engines while a card
the layout uses holds more VRAM than its limit: a running game takes many GB. The default is
3.0 GB, above what a desktop alone holds (compositor, shell, browser, about 2 GB) and below a game.
The refusal names the limit that applied: `[!!] GPU nvidia busy (> 1.0 GB used)`.

### max_used_gb

**Where to set it:** `[gpu_guard] max_used_gb` in `nova.toml`. There is no environment variable;
`VRAM_MAX_USED_GB` in the environment (`<home>/nova.env` or `SRCTL_SET` too) is a separate,
per-start override for every card.

**What it does:** the used VRAM, in GB, above which novactl calls a card busy and refuses to start.

**Default and values:** `3.0` GB. A number greater than 0.

**When to change it:** raise it when Nova refuses to start on a desktop that is merely busy; lower
it to catch a game earlier.

**Trade-off:** too high and a game's memory is taken, so an engine may fail to fit; too low and a
normal desktop blocks a start.

### max_used_gb_by_gpu

**Where to set it:** `[gpu_guard.max_used_gb_by_gpu]` in `nova.toml`, one key per card.

**What it does:** a limit for one card, named as a layout's `[gpu]` names it (a vendor such as
`nvidia`, or a PCI slot).

**Default and values:** empty (every card uses `max_used_gb`). A number greater than 0 for each
card. The first card, which a layout does not name, goes by its vendor (`amd` on an AMD layout) or
`main`.

**When to change it:** give a small card a tighter limit and a big shared card a looser one.

**Trade-off:** a card without its own key uses the all-card limit; a value of 0 or less, an unknown
key or a key that is not a table stops a start with an error naming the file and the key.

```toml
[gpu_guard]
max_used_gb = 3.0                  # every card

[gpu_guard.max_used_gb_by_gpu]     # one card's own limit
nvidia = 1.0
```

Precedence, last wins: the all-GPU `max_used_gb` (3.0 GB when unset), then the card's own limit,
then `VRAM_MAX_USED_GB`. `speakrail config show --json` carries the limits as `gpu_guard`, which is
how novactl reads them from the same config `speakrail run` starts.

### stack platform — `NOVA_PLATFORM`

**Where to set it:** `[stack] platform` in `nova.toml`, or `NOVA_PLATFORM`.

**What it does:** pins the hardware platform Nova runs on instead of detecting the one whose card
has the most memory.

**Default and values:** empty (detected). A name from `platforms/` — `amd`, `cuda` or `apple`.

**When to change it:** on a machine with two kinds of GPU, to keep Nova on one; the names come from
each `platforms/<folder>/platform.toml`.

**Trade-off:** pinning the wrong platform finds no card and warns; leaving it empty picks the card
with the most memory.

```toml
[stack]
platform = "amd"
```

### The layout

**What it is:** a layout (also called a preset) says which engines run (speech recogniser, language
model, voice) and on which graphics card. It is one file per setup in `nova_core/configs/`;
`nova_core/configs/README.md` lists them and which hardware each fits. You normally pick one and
do nothing else.

**Where to set it:** `layout = "<name>"` in `nova.toml`, above any `[table]`. Empty: Nova picks the
tested layout that fits your machine.

**When to change it:** you moved to different hardware, or want a different model size.

```toml
layout = "nvidia-12b-24gb"
```

`speakrail config` shows what Nova would pick and why; `speakrail config layout` lists every setting
of the layout in effect and where each came from (`[nova.toml]` or the layout's own name).

**Which layout starts:**

- `speakrail run` and `scripts/amd/novactl.sh up` start the layout `nova.toml` names when you give
  no `--config`. `--config NAME` runs that layout as shipped; the overrides belong to the layout
  `nova.toml` names.
- novactl: `layout` or `layout_file` wins over the config the last good start remembered, which it
  uses only when `nova.toml` names none. It prints one line to stderr (`novactl: config NAME: why`)
  saying which it chose, so editing `layout` takes effect at the next `up`.
- `speakrail config migrate ~/.nova/configs/mine.toml` prints the `layout` line and
  `[layout_override]` tables that give a private layout file back over the nearest preset
  (`--preset NAME` picks another). It writes nothing: put the lines in `nova.toml` (the `layout`
  line above its first `[table]`) and move the old file away. What an override cannot express is
  printed as a `# not carried` comment.

**Advanced options for this area:** [adjusting a layout](#adjusting-a-layout), [a private layout file](#a-private-layout-file).

## Access and network

### stack ui_host — `UI_HOST`

**Where to set it:** `[stack] ui_host` in `nova.toml`, or `UI_HOST`.

**What it does:** the address the web page listens on.

**Default and values:** `127.0.0.1` (this computer only). An address such as `0.0.0.0` (every
interface) or a tailnet address.

**When to change it:** only when a proxy or another device must reach the page directly; the
`tailscale` plugin does its own serving and needs no change here.

**Trade-off:** anything other than loopback exposes the page to the network, and with
`require_key = false` Nova refuses to start; use the access key and a trusted network.

```toml
[stack]
ui_host = "127.0.0.1"
```

### stack ui_port — `UI_PORT`

**Where to set it:** `[stack] ui_port` in `nova.toml`, or `UI_PORT`.

**What it does:** the port the web page listens on.

**Default and values:** `8080`. A free port from 1 to 65535.

**When to change it:** when another program already uses 8080.

**Trade-off:** every bookmark and link to the page must use the new port.

```toml
[stack]
ui_port = 8090
```

### access require_key — `NOVA_REQUIRE_KEY`

**Where to set it:** `[access] require_key` in `nova.toml`, or `NOVA_REQUIRE_KEY`.

**What it does:** whether the page needs its access key for agent hand-offs, the settings drawer and
restart. `false` makes every page trusted.

**Default and values:** `true`. Only a word that says off (`0`, `false`, `no`, `off`) turns it off;
a typo keeps it on.

**When to change it:** almost never. Use it only on a single-user machine with no proxy or port
forward in front of Nova, where you do not want to enter a key.

**Trade-off:** `false` lets anyone who can reach the page use it; Nova refuses to start with it
unless the page listens on this computer only (`127.0.0.1`, `::1` or `localhost`), and exits with
code 1. Even then only a request that names this computer and carries no `Forwarded`,
`X-Forwarded-*`, `X-Real-IP` or `Via` header is trusted.

```toml
[access]
require_key = false
```

### access allowed_hosts — `NOVA_ALLOWED_HOSTS`

**Where to set it:** `[access] allowed_hosts` in `nova.toml`, or `NOVA_ALLOWED_HOSTS`; the
environment variable wins.

**What it does:** extra host names the page may be opened under. The server only answers a browser
that reaches it by `localhost`, `127.0.0.1`, `[::1]`, the `ui_host` name, or a name listed here; a
request under any other name gets "403 this host name may not use this server". That is what stops
another website from using Nova through DNS rebinding (a site that makes its own name point at this
computer).

**Default and values:** empty. A comma-separated list of host names or addresses without a port,
for example `nas.lan, mini.lan`. Names are not case-sensitive. An SSH tunnel to
`localhost` or `127.0.0.1` needs nothing; the `tailscale` plugin's own socket needs nothing.

**When to change it:** the page or the API shows 403 "this host name may not use this server" because
you open Nova by a LAN name or address (the server listens on `0.0.0.0`, or a proxy forwards the
original name).

**Trade-off:** every name listed can use the voice session, so list only names that point at this
computer. A name here is also treated like `ui_host` for the page's own controls.

```toml
[access]
allowed_hosts = "nas.lan, mini.lan"
```

### The access key — `SPEAKRAIL_ACCESS_KEY`

**Where to set it:** `secrets.env` in the home as `SPEAKRAIL_ACCESS_KEY`, or the environment. It is
never in `nova.toml`.

**What it does:** the key that gives a page the drawer, agent hand-offs and restart. A page without
it can still talk. The page asks for it in a dialog, checks it with Nova, and keeps it on that
device if "Remember on this device" is ticked; `?ck=<key>` in the address still works and is
removed from the address bar.

**Default and values:** no key. At least 24 characters while `require_key` is true, or Nova will
not start (exit code 1).

**When to change it:** set one whenever the page is reachable by anything other than you; change it
if it has been shared.

**Trade-off:** every device must enter it once; forgetting it is one command (`Forget key on this
device`) or one new key.

```bash
python3 -c 'import secrets;print(secrets.token_urlsafe(32))'
# put the result in <home>/secrets.env:
# SPEAKRAIL_ACCESS_KEY=...
```

### Tailnet access

The `tailscale` plugin serves Nova over HTTPS on your Tailscale tailnet, tailnet only, and trusts
the logins you list as if they had the key. It never turns on Funnel, so nothing is exposed to the
internet. Its settings (`trusted_logins`, `hostname`, `binary`) and the one-time
`sudo tailscale set --operator=$USER` are in
[plugins/tailscale/README.md](../plugins/tailscale/README.md#settings).

**Advanced options for this area:** [restart_cmd](#restart_cmd--speakrail_restart_cmd), [srctl](#srctl--speakrail_srctl), [service_unit](#service_unit--nova_service_unit).

## Settings that moved

Settings that a plugin replaced are no longer read. If one is still set, the start-up line names it
and says what replaced it.

Self-improvement is the `self_improve` plugin now (`plugins/self_improve/README.md`). That retires
`SPEAKRAIL_IMPROVE_DIR`, `SPEAKRAIL_FORK`, `SPEAKRAIL_PORT_REPO`, `SPEAKRAIL_WORKTREES`,
`SPEAKRAIL_SESSIONS` and the `improve` folder in the home. The search settings are the
`web_search` plugin's; the memory settings are the `memory` plugin's; the persona and voice tables
keep their own settings; each plugin README says which old variable it replaces.

## What leaves the machine

Web search, places and transit, calendar and Home Assistant contact their services when their tools
are used. The [README's plugin table](../README.md#plugins) lists the hosts.

These send conversation text to a hosted model, and each has its own switch:

- Hand-offs to Claude Code or Hermes Agent: the `claude_code` and `hermes` plugins.
- Asking the bigger model (`ask_frontier`): the `fireworks` plugin, which is paid, or the `hermes`
  plugin with `frontier = true`.
- Summarising long conversations: `SPEAKRAIL_SUMMARISE=1` and the `hermes` plugin
  (`plugins/hermes/README.md`).
- Conversation digests and automatic memory: the `memory` plugin with `auto = true`
  (`plugins/memory/README.md`).

# Advanced

These settings are for hand-built setups: most people never need them. Each area above links to its
group here, and a normal start takes the engine and layout ones from the layout.

## Advanced: turns and end of turn

### End-of-turn numbers that belong to the setup

**Advanced: most people never need this.** `turn_k` (how many frames in a row must reach `turn_tau`;
3 in the code, 1 in every setup that ships, the number the head was benchmarked with) and
`peek_frames` (how many frames of look-ahead the recogniser is asked for when peeking; 0 means
delay/80 + 2, which is 8) are tuned with the head, not with your taste. They have no environment
variable: set them through `[layout_override.harness]` in `nova.toml`. The recogniser's 480 ms `delay_ms` is not a setting at
all: the head is trained at that delay.

```toml
[layout_override.harness]
turn_k = 1
peek_frames = 10
```

## Advanced: voices and speech

### tts_url — `TTS_URL`

**Where to set it:** `TTS_URL` only.

**What it does:** the address of the speech server. Empty uses the engine's own default port.

**Default and values:** empty. An `http://host:port` address.

**When to change it:** only when the speech server runs on another computer or port.

**Trade-off:** a wrong address means no voice; there is no fallback.

```toml
# Advanced: most people never need this.
# export TTS_URL=http://127.0.0.1:9000
```

### tts_model — `TTS_MODEL`

**Where to set it:** `TTS_MODEL` only.

**What it does:** the model `audiocpp_server` loads for the Pocket engine.

**Default and values:** `pocket-tts`. A model name the engine knows.

**When to change it:** only with a Pocket setup that ships another model.

**Trade-off:** a name the engine does not have stops speech from starting.

```toml
# Advanced: most people never need this.
# export TTS_MODEL=pocket-tts
```

### breeze_voices_dir — `BREEZE_VOICES_DIR`

**Where to set it:** `BREEZE_VOICES_DIR` only.

**What it does:** the folder holding cloned Breeze voices.

**Default and values:** empty, which means `breeze-cpp/voices` inside the models folder
(`<home>/models/breeze-cpp/voices`, or under `[stack] models_dir` when you set that), where the
Breeze engine keeps saved voices. A folder path.

**When to change it:** when you keep cloned voices somewhere else.

**Trade-off:** a wrong folder hides those voices from the drawer.

```toml
# Advanced: most people never need this.
# export BREEZE_VOICES_DIR=$HOME/voices
```

## Advanced: persona and prompt

### persona_dir — `PERSONA_DIR`

**Where to set it:** `PERSONA_DIR` only.

**What it does:** the folder holding one `<persona>.md` per persona.

**Default and values:** empty, which means `<home>/personas` (`~/.nova/personas` unless `NOVA_HOME`
says otherwise). A folder path; the folder need not exist until you make a persona file.

**When to change it:** when you keep your persona files elsewhere.

**Trade-off:** a wrong folder leaves only the built-in persona.

```toml
# Advanced: most people never need this.
# export PERSONA_DIR=$HOME/personas
```

### summarise — `SPEAKRAIL_SUMMARISE`

**Where to set it:** `SPEAKRAIL_SUMMARISE` only (there is no `nova.toml` key); it needs the
`hermes` plugin or another plugin that fills the helper slot.

**What it does:** when the conversation fills, the older part is summarised by a hosted model
through the helper instead of being wiped. If the summary fails, Nova falls back to the wipe.

**Default and values:** `false`. `1`, `true`, `yes` or `on` turn it on.

**When to change it:** turn it on when long conversations lose their beginning; leave it off to
keep everything on this machine.

**Trade-off:** it sends the older conversation to your Hermes' model provider and costs time at the
moment the context fills.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_SUMMARISE=1
```

### summarise_at — `SPEAKRAIL_SUMMARISE_AT`

**Where to set it:** `SPEAKRAIL_SUMMARISE_AT` only.

**What it does:** the fraction of `max_ctx` at which summarising starts.

**Default and values:** `0.80`. A fraction from 0 to 1.

**When to change it:** lower it to summarise earlier and leave more room; raise it to wait longer.

**Trade-off:** earlier loses detail sooner; later risks hitting the limit mid-turn.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_SUMMARISE_AT=0.7
```

### summarise_keep — `SPEAKRAIL_SUMMARISE_KEEP`

**Where to set it:** `SPEAKRAIL_SUMMARISE_KEEP` only.

**What it does:** how many of the most recent history lines (user and assistant) stay verbatim
beside the summary.

**Default and values:** `6` lines. A whole number of at least 1.

**When to change it:** raise it when the recent back-and-forth is being lost; lower it to shrink
the prompt.

**Trade-off:** more verbatim lines keep continuity and take context; fewer rely on the summary.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_SUMMARISE_KEEP=8
```

### summarise_chars — `SPEAKRAIL_SUMMARISE_CHARS`

**Where to set it:** `SPEAKRAIL_SUMMARISE_CHARS` only.

**What it does:** the size of the summary block that goes into the prompt, in characters.

**Default and values:** `700` characters. A positive whole number.

**When to change it:** raise it when the summary is too thin to be useful; lower it to save context.

**Trade-off:** a longer summary keeps more and costs prompt space on every turn.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_SUMMARISE_CHARS=900
```

### summarise_timeout_s — `SPEAKRAIL_SUMMARISE_TIMEOUT_S`

**Where to set it:** `SPEAKRAIL_SUMMARISE_TIMEOUT_S` only.

**What it does:** how long the helper may take to write a summary before Nova gives up and wipes.

**Default and values:** `45.0` seconds. A positive number.

**When to change it:** raise it on a slow hosted model that times out; lower it so a stuck summary
does not delay the conversation.

**Trade-off:** longer waits for a summary and can stall the turn; shorter gives up on slow models.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_SUMMARISE_TIMEOUT_S=60
```

### notes — `NOTES`

**Where to set it:** `NOTES` only (a layout's `[harness]` also sets it).

**What it does:** listening notes: the base model takes notes while you speak, which helps long or
corrected requests.

**Default and values:** `true`. `1` turns it on; any other value turns it off.

**When to change it:** turn it off on a small card where it costs memory (some AMD layouts do).

**Trade-off:** off saves memory and can lose detail in long requests; on costs memory.

```toml
# Advanced: most people never need this.
# export NOTES=0
```

### interject — `INTERJECT`

**Where to set it:** `INTERJECT` only.

**What it does:** whether the model may offer a short remark while you keep talking.

**Default and values:** `true`. Only `0` turns it off; any other value leaves it on.

**When to change it:** turn it off if the remarks interrupt your train of thought.

**Trade-off:** off is calmer but loses the backchannel that makes Nova feel alive.

```toml
# Advanced: most people never need this.
# export INTERJECT=0
```

### update_check — `SPEAKRAIL_UPDATE_CHECK`

**Where to set it:** `SPEAKRAIL_UPDATE_CHECK` only.

**What it does:** `speakrail status` says when a newer version is out, asking the repository at most
once a day.

**Default and values:** `true`. Only `0` turns it off; any other value leaves it on.

**When to change it:** turn it off on a machine that must not contact the network, or when the
notice is noise.

**Trade-off:** off means you will not hear about updates; on makes one small network request a day.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_UPDATE_CHECK=0
```

## Advanced: plugins

### plugin_dirs — `SPEAKRAIL_PLUGIN_DIRS`

**Where to set it:** `SPEAKRAIL_PLUGIN_DIRS` only (a list cannot be written in `nova.toml`).

**What it does:** the folders plugins are found in, separated by the operating system's path
separator (`:` on Linux). Setting it replaces the default folders.

**Default and values:** empty, which means `<clone>/plugins` (the plugins that ship with Nova) then
`<home>/plugins` (your own).

**When to change it:** only when you keep plugins in another folder.

**Trade-off:** setting it can hide the shipped plugins; include the clone's folder yourself if you
still want them.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_PLUGIN_DIRS=$HOME/my-plugins
```

### plugin_data_dir — `SPEAKRAIL_PLUGIN_DATA_DIR`

**Where to set it:** `SPEAKRAIL_PLUGIN_DATA_DIR` only.

**What it does:** where each plugin keeps its own files, one folder per plugin.

**Default and values:** empty, which means `<home>/plugin_data`.

**When to change it:** when plugin data should live on another disk.

**Trade-off:** a new folder starts with empty plugin data; old data is not read from the old place.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_PLUGIN_DATA_DIR=/mnt/data/nova-plugins
```

### Plugin time limits

**Where to set them:** environment only.

- `SPEAKRAIL_PLUGIN_TOOL_TIMEOUT_S` (`plugin_tool_timeout_s`) — a plugin tool that takes longer is
  answered with an error. Default `8.0` seconds.
- `SPEAKRAIL_PLUGIN_EVENT_TIMEOUT_S` (`plugin_event_timeout_s`) — a plugin event handler that takes
  longer is given up on. Default `5.0` seconds.
- `SPEAKRAIL_PLUGIN_SLOT_TIMEOUT_S` (`plugin_slot_timeout_s`) — a call core makes to a plugin's slot
  that takes longer is given up on. Default `8.0` seconds.
- `SPEAKRAIL_PLUGIN_PANEL_TIMEOUT_S` (`plugin_panel_timeout_s`) — a drawer panel that takes longer is
  left out of that poll (the drawer polls every 3 s). Default `3.0` seconds.
- `SPEAKRAIL_PLUGIN_FACT_MAX_CHARS` — a plugin prompt fact longer than this is left out (it is in
  every prompt and eats the context). Default `4000` characters.

**What they do:** they bound how long a plugin may take before core moves on, so one slow plugin
cannot freeze the conversation or the drawer.

**When to change them:** raise a limit when a plugin you trust is cut off on a slow machine; lower
one to keep the conversation snappy. Lower `plugin_fact_max_chars` when prompt space is tight, and
keep the `memory` plugin's `max_chars` and `digest_chars` below it.

**Trade-off:** a longer limit waits on a plugin and delays the answer; a shorter one gives up on
work that might have finished.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_PLUGIN_TOOL_TIMEOUT_S=12
```

### tasks_file — `SPEAKRAIL_TASKS_FILE`

**Where to set it:** `SPEAKRAIL_TASKS_FILE` only.

**What it does:** the file holding hand-offs and questions, so a restart can report what it
stopped.

**Default and values:** empty, which means `<home>/tasks.json`.

**When to change it:** almost never; use it when that file must live elsewhere.

**Trade-off:** a new path starts with no record of earlier hand-offs.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_TASKS_FILE=/mnt/data/nova-tasks.json
```

## Advanced: access and network

### restart_cmd — `SPEAKRAIL_RESTART_CMD`

**Where to set it:** `SPEAKRAIL_RESTART_CMD` only.

**What it does:** the command the drawer's Restart runs, detached. When it is empty, Restart runs
`scripts/amd/novactl.sh restart` from the copy of Nova you installed with `install.sh --source`
(or a script you named in [`srctl`](#srctl--speakrail_srctl)); an install that has neither shows
the button disabled with the reason, and the API answers 501.

**Default and values:** empty. A shell command line.

**When to change it:** when the drawer says "no restart command is known on this install", or your
restart is something else (another service manager, another folder).

**Trade-off:** a wrong command can leave Nova stopped. The command gets a small environment, listed
below, and no secret.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_RESTART_CMD="systemctl --user restart nova.service"
```

**What the drawer's restart carries over.** The drawer's restart gets only `PATH`, `HOME`,
`SRCTL_SET`, `VRAM_MAX_USED_GB`, `NOVA_HOME`, `SPEAKRAIL_HOME`, `NOVA_CONFIG` and
`SPEAKRAIL_CONFIG` from Nova's environment. No secret is passed on. novactl's `NOVA_ENV_FILE`,
which names a settings file other than `$NOVA_HOME/nova.env`, is not among them: if you use the
drawer's restart with novactl, keep its settings in the default `$NOVA_HOME/nova.env`.

A setting you exported in the shell that first started Nova is lost on a drawer restart, so put it
in `nova.env` or `nova.toml`. A `SPEAKRAIL_RESTART_CMD` that needs another variable has to set
it in its own command line (`NAME=value your-command`) or read it from a file.

### srctl — `SPEAKRAIL_SRCTL`

**Where to set it:** `SPEAKRAIL_SRCTL` only.

**What it does:** a restart script of your own the drawer uses when `restart_cmd` is empty: it is
run as `<script> down` and then `<script> up`.

**Default and values:** empty (the drawer uses the shipped `novactl.sh`). A path to an existing
file; a path that does not exist is ignored.

**When to change it:** almost never: use `restart_cmd` instead.

**Trade-off:** a script that does not take `down` and `up` leaves Nova stopped.

```toml
# Advanced: most people never need this.
# export SPEAKRAIL_SRCTL=$HOME/bin/my-nova-control.sh
```

### service_unit — `NOVA_SERVICE_UNIT`

**Where to set it:** `NOVA_SERVICE_UNIT` only (the shipped `nova.service.in` sets it).

**What it does:** the systemd unit live runs as. A child that must outlive a stop of it needs a
cgroup of its own.

**Default and values:** empty, which means Nova is not a service.

**When to change it:** only when you run Nova under another unit name.

**Trade-off:** a wrong unit name makes a restart unable to detach its replacement properly.

```toml
# Advanced: most people never need this.
# export NOVA_SERVICE_UNIT=nova.service
```

## Advanced: the layout

### Adjusting a layout

Most people never need this. Write down only what differs on your
machine; you keep every other setting of the preset, and a later fix to the preset reaches you. Example
for a machine with an AMD and an NVIDIA card: `amd-nvidia-split` runs the 12B model and Breeze on the
AMD card and the recogniser on the NVIDIA one. Its two memory peaks are estimates, so a machine that
measured them overrides `memory_peak_gib` and `[layout_override.gpu_peak_gib] nvidia`.

```toml
layout = "amd-nvidia-split"

[layout_override]
memory_peak_gib = 13.0            # a number of the layout file

[layout_override.harness]         # a table of the layout file, same names
voice = "my-saved-voice"

[layout_override.gpu]             # an engine on another card: a vendor or a PCI slot
asr = "0000:02:00.0"

[layout_override.gpu_peak_gib]    # that card's peak, named as [gpu] names it
"0000:02:00.0" = 3.8
```

Rules for overrides:

- The tables are those of a layout file, merged into the preset's key by key before the usual check.
  The one exception is `gpu_peak_gib`: if given, it replaces the preset's table (its keys are the cards
  `gpu` names, so moving an engine to another card means giving that card's peak).
- You can override `description`, `platform`, `priority`, `memory_peak_gib`, `disk_gib` and the
  tables `engines`, `harness`, `params`, `gpu`, `gpu_peak_gib`, `run` and `fidelity`. `name`,
  `status`, `evidence`, `download` and `patch` say which layout it is and what it was tested on, so
  they cannot be overridden.
- An unknown key stops Nova with an error naming `nova.toml` and the key. In
  `[layout_override.params]` that also holds for an engine the layout does not run and for a param
  the engine does not have (its manifest's params and `port_<name>` ports). Errors name the key and
  the expected type, never the value you wrote.

### A private layout file

`layout_file = "~/my-layout.toml"` names a full layout file of
your own instead (the old way: the same file may also stay in `<home>/configs/`); `[layout_override]`
works over it too. `layout` and `layout_file` together are an error, and so are overrides without
either. The file's `name` must not be that of a preset or of a file in `<home>/configs` (other than
that very file): it would replace that layout for `--config`, so Nova refuses it and asks for another
name.

## Advanced: engines and paths

These are for a hand-built setup. A normal start takes them from the layout; most people never
change them.

| Setting (environment) | Default | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `ASR_URL` (`asr_url`) | `ws://127.0.0.1:8765/v1/transcribe` | The speech recogniser's address. Change it when the recogniser runs on another port or computer; a wrong address means nothing is heard. |
| `LLM_URL` (`llm_url`) | `http://127.0.0.1:8001/v1/completions` | The language model's address. Change it when the model runs elsewhere; a wrong address means no replies. |
| `LLM_LORA` (`llm_lora`) | `speakrail` | The adapter the model is asked for. Change it only with a different checkpoint; a name the engine lacks stops replies. |
| `LLM_BASE_MODEL` (`llm_base_model`) | `speakrail-base` | The base model used for notes. Change it with a different checkpoint; a wrong name breaks the notes model. |
| `SPEAKRAIL_HOME` / `NOVA_HOME` (`home`) | `~/.nova` | Nova's home: settings, secrets, models, logs. Change it to keep several setups apart; everything below it moves with it. |
| `MODELS_DIR` (`models_dir`) | empty (`<home>/models`) | Where downloaded models live. Change it to share them between setups; a new folder means downloading them again. |
| `SPEAKRAIL_ENGINES_PATH` (`engines_path`) | empty | Extra folders to find engines in, separated by the OS path separator. Change it for out-of-tree engines; a wrong folder hides them. |
| `SPEAKRAIL_TOKENIZER_DIR` (`tokenizer_dir`) | `<repo>/models/speakrail-gemma/tokenizer` | The tokenizer the turn head uses. Change it only with a matching checkpoint; a mismatch miscounts context. |
| `PHRASE_CACHE_DIR` (`phrase_cache_dir`) | `<repo>/run/phrase_cache` | Where pre-rendered phrases are cached. Change it if the checkout is read-only; a new folder re-renders them. |
| `SESSIONS_DIR` (`sessions_dir`, `[logging] sessions_dir`) | empty (not saved) | Where finished sessions are saved. Set it to keep transcripts and audio; it grows on disk. |
| `SPEAKRAIL_SESSION_AUDIO` (`session_audio`, `[logging] session_audio`) | `true` | Whether a saved session includes its audio (`0` off, any other value on). Turn it off to save disk; you lose the recording. |
| `IDLE_OFFLOAD_MIN` (`idle_offload_min`) | `-1.0` | Minutes with no session before engines unload; `-1` is the platform's default, `0` never. Raise it to free memory sooner; a low value reloads models more often. |
| `BREEZE_INT8` (`breeze_int8`) | `backbone,text_encoder,depth` | Which Breeze parts run in 8-bit. Change it only to trade memory for quality; more 8-bit saves memory and can soften the voice. |
| `NO_COLOR` (`no_color`) | off | Keeps terminal output plain. Set it for logs that must not contain colour codes; nothing else changes. |
| `SPEAKRAIL_HOST_URL` (`host_url`) | empty | Internal: `speakrail run` sets the harness's control address. Do not set it by hand. |
| `SPEAKRAIL_SETTINGS` (`settings_file`) | empty (`<home>/settings.json`) | Where the drawer saves its picks. Change it to keep drawer settings apart; a new file means the picks start over. |

## Advanced: internals

These belong to the checkpoint or the turn-taking engine. They are environment variables (or, for
the tuned ones, a layout's `[harness]` table). *Advanced: most people never need this.*

| Setting (environment) | Default | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `SPEC` (`spec`) | `true` | Whether a speculative reply may start before the turn is committed (`1` on, any other value off). Turn it off to save compute; answers start later. |
| `PEEK` (`peek`) | `true` | Whether the recogniser may look ahead within a turn (`0` off, any other value on). Turn it off for a recogniser that cannot; the last word can arrive late. |
| `ANT4` (`ant4`) | empty | Experimental early-end triggers, as `<p index>:<tau>[,…]`. Leave it empty unless a checkpoint documents one; a wrong trigger ends turns early. |
| `ANT4_AGE_S` (`ant4_age_s`) | `0.5` | How old an `ANT4` trigger may be, in seconds. Change it only with `ANT4`; a stale trigger misfires. |
| `ANT4_CONFIRM_SKIP` (`ant4_confirm_skip`) | `true` | Whether an `ANT4` trigger skips the confirming peek. Change it only with `ANT4`; skipping can release a reply into a pause. |
| `tool_hold_ms` | `300` | How long a reply's first tool call waits for you to be quiet, in milliseconds. Change it in `[layout_override.harness]`; a higher value delays tools, a lower one can run them while you talk. |
| `decision_bias` | empty | A logit bias per token for the model's decisions, as `<token id>:<bias>[,…]`. Only a checkpoint documents one; a wrong bias changes when the model speaks. |
| `reply_temp` | `0.0` | Reply sampling temperature; `0` is greedy. Raise it for more varied replies (the engine must support sampling); higher values wander. |
| `reply_top_p` | `1.0` | Nucleus sampling for replies; `1` is off and it is used only when `reply_temp > 0`. Lower it to narrow the replies; too low repeats. |
| `reply_top_k` | `0` | Top-k sampling for replies; `0` is off and it is used only when `reply_temp > 0`. Lower it to narrow the replies; too low repeats. |

The tuned four (`decision_bias`, `reply_temp`, `reply_top_p`, `reply_top_k`) have no environment
variable and no `nova.toml` table of their own: a layout sets them in `[harness]`, and you can
override them with `[layout_override.harness]` as shown under
[end-of-turn numbers](#end-of-turn-numbers-that-belong-to-the-setup).

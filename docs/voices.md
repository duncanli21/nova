# Making your own Breeze voice

Nova's Breeze engine can speak in a voice cloned from a short reference recording. The clone is only
as good as the reference: Breeze copies the timbre, the accent and the pacing of whatever it hears,
including room noise and music. This page covers the rights question first, then recording, cleaning,
the transcript, registering the voice with Nova, and what reference length changes. The five voices
that already ship with Nova are listed first; you do not need to make one to use them.

**The short version:** record 10-15 seconds of one person speaking naturally in a quiet room, save
it as a WAV, type out exactly what was said, and register it ([A saved voice](#a-saved-voice-recommended)).
Everything else on this page is detail. A "reference" below means that recording, and "Breeze" is the
speech engine that does the cloning. Voice settings in `nova.toml` are in
[docs/configuration.md](configuration.md#voices-and-speech).

## The voices that ship with Nova

Nova ships five Breeze voices. They are synthetic references, not recordings of people, and you can
pick them in the drawer or say "switch to heart voice" with the `voice_switch` plugin:

| Voice | Sounds like | Accent |
| --- | --- | --- |
| `heart` | warm, clear, even pace | US |
| `ivy` | clear, friendly, precise | British |
| `michael` | warm, conversational | US |
| `george` | warm, measured, grounded | British |
| `fenrir` | deep, steady, calm | US |

Each one lives in `nova_core/src/speakrail/harness/voices/<voice>/`: a `reference.wav` rendered with
Kokoro-82M (Apache-2.0), its exact `transcript.txt`, and a `LICENSE-NOTE.md`. The reference is the
thing that ships; the `.breeze` file Breeze saves stays on your machine, so nothing model-derived
enters the repository and a Breeze rebuild can remake the voice from the WAV.

At start, Nova registers any of the five your Breeze server does not already have. It only adds
missing names: a voice of your own called `heart` is never replaced. To turn this off, set
`default_voices = false` under `[tts]` in `nova.toml` (or `TTS_DEFAULT_VOICES=0`); see "Voices" in
[docs/configuration.md](configuration.md). With it off, add a voice yourself with the guide below.

`female_a` was the earlier Breeze-generated default. It is retired because Breeze's non-commercial
licence does not fit a default that ships with an Apache-2.0 repository; a `nova.toml` that still
names it gets `heart` with one log line and keeps working.

## Consent and rights first

Only use audio you have the right to use, and only clone a voice you have the right to clone:

- your own voice;
- someone who has agreed, ideally in writing, to be cloned and to how the result will be used;
- a recording whose licence allows both the recording and a derived voice to be used and shared.

Do not clone public figures, actors, presenters or singers, and do not clone performances from film,
television, games, advertisements or music, even a few seconds. A licence to listen to something is
not a licence to clone it, and a site's terms of service may forbid it even when the file is public.
If you plan to share the voice, check that the licence allows redistribution; CC BY needs attribution,
and CC BY-NC or CC BY-ND audio is not suitable for a voice that ships with the project.

The Breeze TTS 2 weights are released under BreezeBlue's Research and Non-Commercial License
(https://huggingface.co/BreezeBlue/Breeze-TTS-2), so Nova's Breeze engine is for research and
non-commercial use. That does not give you any rights in the reference audio: the two questions are
separate.

## Recording your own voice

- A quiet room with soft furnishings. Turn off fans, air conditioning and anything that hums.
- A phone or laptop microphone is fine. Use one speaker, close enough that the level is healthy.
- Record 10-15 seconds of continuous, natural speech. Do not read a list; read a paragraph.
- Keep an even pace and normal volume. Do not whisper or perform. The clone copies the delivery, so
  record the way you want Nova to sound.
- No music, no background talk, no long pauses, no plosive pops into the microphone.
- Leave headroom: the loudest peaks should sit a little below the maximum (around -6 dBFS; 0 dBFS is
  the loudest a file can hold, where it distorts). If your recorder shows a level meter, keep it out of
  the red.

Breeze converts any WAV to mono at the model's 24 kHz (24,000 samples a second) itself, so a 24 kHz mono WAV saves a step and keeps
the file small:

```bash
ffmpeg -i recording.wav -ar 24000 -ac 1 -c:a pcm_s16le reference.wav
```

## From a recording you already have the rights to

Extract the audio track first (this works for a video or audio file):

```bash
ffmpeg -i input.mp4 -vn -ac 1 -ar 24000 take.wav
```

Then pick **one continuous 10-15 second stretch**, one speaker, even delivery. Do not splice several
scenes together: the pacing jump between cuts is cloned along with the voice, and a reference that
changes pace mid-clip gives an unstable result. Check who is speaking before you cut; overlapping
speakers, laughter or a second voice in the background contaminate the clone. A single clean sentence
from one person is worth more than a longer clip with a second speaker in it.

Longer is not automatically better. Breeze's documentation puts the working range at five to fifteen
seconds of clean speech (`Breeze-TTS-2.cpp/docs/cli.md`, "`--ref-audio`"), and a longer reference
carries more of that particular clip's pacing into every reply; see
[Reference length](#reference-length) for measurements.

## Cleaning

If the only copy you have has music or a strong background, separate the voice first. Demucs (MIT) is
a local option:

```bash
demucs --two-stems=vocals take.wav
# use separated/htdemucs/take/vocals.wav
```

Then run the same chain used for Nova's candidate voices:

```bash
ffmpeg -i vocals.wav \
  -af "afftdn=nr=12:nf=-50,highpass=f=70,loudnorm=I=-20:TP=-2:LRA=7" \
  -ar 24000 -ac 1 -c:a pcm_s16le reference.wav
```

What each step is for:

- `afftdn=nr=12:nf=-50` — broadband noise reduction, 12 dB, noise floor -50 dB. It removes hiss and
  fan noise. More than about 12 dB starts to hollow out the voice, and Breeze will clone that
  hollow sound too.
- `highpass=f=70` — removes rumble below 70 Hz: traffic, handling, desk thumps and microphone
  proximity. Speech fundamentals sit above this.
- `loudnorm=I=-20:TP=-2:LRA=7` — normalizes to -20 LUFS integrated, with a -2 dBTP ceiling and a
  loudness range of 7 LU. The reference arrives at a consistent level, with headroom, and cannot
  clip. One pass is enough for a short clip.
- `-ar 24000 -ac 1` — the model's rate and mono, so the file is predictable and small.

Cleaning is optional. If the raw recording is already quiet and even, use it: noise reduction and
separation leave artefacts, and the clone copies artefacts as faithfully as it copies the voice.

Check the result before using it:

```bash
ffprobe -v error -show_entries format=duration -of csv=p=0 reference.wav
ffmpeg -i reference.wav -af volumedetect -f null -
```

The duration should be 10-15 seconds, the mean level around -20 dB (not much louder or quieter),
and the peak below 0 dB. Listen
on headphones: if the cleaning made the voice watery or thin, go back to the uncleaned clip.

## The transcript

Breeze needs the exact words spoken in the reference, not a summary and not a description. Write it
as you would read it aloud, with the contractions and punctuation that match the delivery. Do not add
speaker labels, timestamps or stage directions.

A local speech-to-text tool such as faster-whisper (MIT) gives you a first draft; correct it by hand
against the audio. Names, numbers and unusual words are where it is most likely to be wrong, and a
transcript that does not match the audio makes the clone align text to the wrong sounds.

For Nova's clip mode, save the transcript beside the WAV with the same stem: `reference.wav` and
`reference.txt`.

## Registering the voice with Nova

You do not start Breeze yourself (Nova does), but you need its address to register a voice, and
that depends on the engine: `http://127.0.0.1:8137` for the
bundled C++ engine (`nova_core/engines/tts/breeze-cpp/engine.toml`) and
`http://127.0.0.1:7860` for the Docker engine (`nova_core/engines/tts/breeze-docker/engine.toml`).
The examples below use the C++ engine's address:

```bash
TTS=http://127.0.0.1:8137
```

There are two ways to give it a voice.

### A saved voice (recommended)

Save the reference on the Breeze server once. It appears in the drawer's voice list and can be picked
or switched to by voice:

```bash
curl -X POST "$TTS/v1/voices" \
  -F "ref_audio=@reference.wav" \
  --form-string "ref_text=The exact words spoken in the reference." \
  --form-string "name=my-voice" \
  --form-string "description=Calm, low, British man"
```

Use `-F` for the file and `--form-string` for text (a text value beginning with `(` would otherwise
be read by curl as the start of a multipart group). Names may use letters, digits, dash and
underscore, up to 64 characters. The server writes `my-voice.breeze` into its voices folder, next to
the other saved voices, and lists it straight away.

Then pick it in Nova's drawer, or make it the default in `<home>/nova.toml`:

```toml
[assistant]
voice = "my-voice"
```

(`<home>` is `~/.nova` unless `NOVA_HOME` says otherwise.) If the `voice_switch` plugin is enabled,
you can also say "switch to my-voice voice".

### A reference clip in the settings

If you do not want a saved voice, point Nova at the WAV and its sibling `.txt`:

```toml
[assistant]
voice = "/absolute/path/to/reference.wav"
```

Nova sends the clip with each Breeze request and the server caches the prepared reference by content.
This takes effect at the next start (the drawer's Restart). It is a good fit for one fixed voice or a
portable setup; a saved voice is better when you want to switch voices while running.

### Testing it

The quickest test is to ask Nova a question. To render a line without the assistant, use Breeze's
speech endpoint directly:

```bash
curl -X POST "$TTS/v1/audio/speech" \
  --form-string "text=Hi, I'm Nova. What would you like to do?" \
  --form-string "voice_id=my-voice" \
  -o test.pcm
ffmpeg -f s16le -ar 24000 -ac 1 -i test.pcm test.wav
```

The body is headerless 24 kHz signed 16-bit mono PCM (`Breeze-TTS-2.cpp/docs/server.md`,
"`POST /v1/audio/speech`"). Two optional Breeze settings matter when you compare takes. `seed` picks the random start: keep it
at 42 so the same text renders the same way each time. `cfg_scale` (default 1.0) is how hard the
voice is pushed toward the optional `instruction` text (a sentence such as "speak slowly"); above 1
it pushes harder; past about 2 the output picks up an audible harshness
(`Breeze-TTS-2.cpp/docs/cli.md`, "`--cfg-scale`").

## Describe a voice

If you have no recording to clone, Nova can design a voice from a description instead. Open the
drawer, find **Describe a voice…** under Conversation (it shows only when the speech engine is
Breeze and the server answers), type a description such as

> warm older man, slow, a slight rasp, close and unhurried

and press **Design a sample**. Breeze renders the line set in `[voice_design] text` (see
[Voice design](configuration.md#voice_design_text--voice_design_text)) with that
description as its direction, and the drawer plays it. Not quite right? **Try another** designs a
new take from the same description with a new seed; a designed voice varies a little each time, so
listen to two or three before choosing. When one is right, give it a name and press **Keep this
voice**.

Keeping uploads the exact clip you just heard to `POST /v1/voices` with the line as its
transcript, so the voice lands in the same place a saved voice does (the Breeze voices folder,
beside the other `.breeze` files) and appears in the drawer's list at once. The file is yours on
this machine and is never part of the repository.

Two settings shape a design (defaults in brackets, full descriptions in
[docs/configuration.md](configuration.md#voice_design_text--voice_design_text)):

- `[voice_design] text`: the line the sample and the reference speak. Fifteen to twenty-five words
  run for roughly 10 to 20 seconds. Its words are also the reference's transcript, so keep them
  exactly as spoken.
- `[voice_design] seconds` (20) and `[voice_design] cfg` (1.5): the longest a kept reference may
  run, and how hard the model follows the description. Raise `cfg` toward 1.7 if the description's
  age or rasp does not arrive; lower it toward 1.0 if the voice sounds forced.

A kept reference under five seconds is refused: it is below the range Breeze's guide recommends
for a reference ("Reference length" below). If a design keeps coming out too short, lengthen the
line rather than raising the cap.

**Licence.** The Breeze TTS 2 weights are research and non-commercial only, and a voice designed
with them is derived from those weights: treat designed voices as for personal use, and do not
ship one in a project or offer it as a service. That is the same rule the rest of this page applies
to the model's output; the description you type and the line it says stay on your machine.

## Reference length

Breeze's docs recommend five to fifteen seconds of clean speech and give no hard maximum
(`Breeze-TTS-2.cpp/docs/cli.md`, "`--ref-audio`"). Within that range, length trades three things:
how much evidence the clone has, how much of the reference's pacing it carries, and how long the
one-off encode takes.

To measure the trade-off, three references were made from the same voice (`af_heart`), at 6.2, 13.0
and 20.3 seconds, cleaned the same way. Each was registered once, then the same line was rendered
five times with a fixed seed, one request at a time. Medians on the development machine (one GPU,
Breeze TTS 2 Q8_0, one stream):

| Reference | One-off encode | First audio chunk | Full render | Audio produced |
| --- | --- | --- | --- | --- |
| 6.2 s | 0.55 s | 0.05 s | 1.57 s | 6.6 s |
| 13.0 s | 1.05 s | 0.06 s | 1.55 s | 6.2 s |
| 20.3 s | 1.62 s | 0.07 s | 1.46 s | 5.6 s |

Reading the table:

- **The one-off encode is the real length cost.** The reference is encoded once when the voice is
  saved or first used, and it grows roughly linearly with the reference: about 80 ms per second of
  audio here. After that the saved voice skips the encode (`docs/server.md`, `voice_id`), so the cost
  is paid once, not per reply. Breeze's own docs put a typical encode at roughly 650 ms and note that
  it lands on time to first audio rather than throughput (`docs/architecture.md`, "Classifier free
  guidance"; `docs/voices.md`, "Voices").
- **Once the voice is saved, the prefix barely moves first audio.** First chunk went from 0.05 s to
  0.07 s across the 6 s to 20 s references. The stream starts with a chunk as small as one frame
  (80 ms of audio) and grows from there (`docs/architecture.md`, "Streaming"), so the clone is
  already speaking while the rest generates. Longer references do not make replies start materially
  later.
- **Throughput tracks audio produced, not reference length.** Full render times were flat, and the
  same line came out 6.6, 6.2 and 5.6 seconds long from the three references. That is the pacing
  effect the docs warn about: cloning copies whatever it hears, so a reference with a brisker or
  slower delivery pulls the reply with it. Audition the reference, not just its timbre.
- **Very short references are outside the documented range.** Breeze's five-second recommendation
  is the practical minimum: under it there are fewer frames for the clone to lock onto, both for
  timbre and for pace.
- **The sweet spot is 10-15 seconds of continuous speech.** It gives the clone enough evidence
  without making the one-off encode expensive or importing a long clip's pacing quirks. Twenty
  seconds still works and was accepted in testing, but the documentation offers no maximum and
  longer has no quality advantage.

## Sharing a voice

Ship the **reference WAV, its transcript and a licence note**, not the saved `.breeze` file.

A `.breeze` file is not audio: it is the codec-encoded reference, tied to the model build that made
it, and Breeze's own docs call it "a cache you can rebuild from the original WAV" and say to keep the
WAV (`Breeze-TTS-2.cpp/docs/voices.md`, "The `.breeze` file"). It is therefore model-derived data
made by non-commercial weights, and a poor thing to redistribute. The WAV and transcript are the
portable, rebuildable form: a loader can register the voice on the user's own Breeze at first start.

If the reference is your own recording, say in the licence note what others may do with it (CC0 and
CC BY 4.0 are simple choices). If it is synthetic speech from a permissively licensed model, name the
model and its licence. You cannot grant rights in someone else's voice, so a licence note is not a
substitute for their consent.

## Troubleshooting

- **Noisy output** — the reference has noise, music or room echo, and Breeze cloned it. Re-record in a
  quieter room, or separate and clean the clip; changing settings will not fix it.
- **Uneven loudness** — run the `loudnorm` step above. Avoid heavy compression; it changes the
  delivery the clone learns.
- **Wrong accent** — the accent comes from the reference. Choose a reference with the accent you
  want; an `instruction` can change delivery, not the speaker's accent.
- **The voice drifts or sounds unstable** — the reference is probably under five seconds, has more
  than one speaker, or changes pace mid-clip. Use one continuous 10-15 second stretch.
- **"no voice called ..."** — the name is wrong, or the voice was never saved on the server. Check
  `curl "$TTS/v1/voices"`; a saved voice is a `.breeze` file in the server's voices
  folder.
- **The first reply after adding a voice is slower** — that is the one-off reference encode, about
  0.5-1.6 seconds for a 6-20 second reference. Later replies reuse the saved voice and skip it.
- **The voice is hard to judge** — use headphones. Phone and laptop speakers remove most of what
  distinguishes one voice from another.

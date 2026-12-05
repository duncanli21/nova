# Changelog

All notable changes to Nova are recorded here. The format follows [Keep a
Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [semantic
versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Dictation, off by default.** Hold a key, speak, and cleaned-up text is typed at the cursor of the
  focused window (`wtype`, or a paste through the clipboard, or a copy). While the key is held Nova
  does not answer you. The cleanup removes fillers and applies spoken corrections, never adds words,
  and falls back to your words as heard. Settings: `[dictation] enabled`, `typer`, `cleanup`,
  `settle_ms` and `max_seconds`. Key bindings call `novactl.sh dictate down|up`; the page has
  `window.novaDesktop.dictate("down"|"up")` for the desktop app.
- **Selection actions, off by default.** With `[dictation] selection_tools`, "summarise this",
  "explain this" and "rewrite this more formally" read the highlighted text, and the model speaks the
  answer or types the rewrite over the highlight (`read_selection`, `replace_selection`,
  `paste_text`). `selection_max_chars` caps what is read.

### Fixed

- A pause in the middle of a sentence no longer lets Nova start answering the half-said sentence:
  when you resume as the reply's first sound is ready, Nova keeps that sound back (up to 1.2 s) and
  drops the reply if your next words show you were not done. `[turns] hold_first_audio`,
  `hold_first_audio_max_ms` and `hold_first_audio_tau` control it.

### Security

- Dictation and the selection tools work only for the page on the computer Nova runs on: a client
  from the network, a tailnet or behind a proxy is refused with a reason. See
  [SECURITY.md](SECURITY.md#dictation-and-selection-actions).
- The `hermes` agent's folder (`agent_cwd`), when empty, is now a folder of its own,
  `<home>/plugin_data/hermes/work`, instead of your home folder, as `claude_code` already does. A
  folder you set is still used as written.

## [0.1.0] - 2026-12-02

The first release. Nova is a full-duplex voice assistant that runs on your own hardware, built on
Speakrail and extended through plugins.

### Added

- **Conversation that behaves like a conversation.** Talk over Nova and it stops; say "mm-hmm" and
  it keeps going; pause mid-sentence without being cut off. A small turn-taking head on the speech
  recogniser decides every 80 ms whether you are speaking, finished or backchanneling, and the
  language model makes one decision per event.
- **Local models by default.** Voxtral Mini 4B Realtime for speech recognition, Gemma 4 (12B or
  E4B) with the Speakrail LoRA for the language model, and Breeze TTS 2 or Pocket TTS for the
  voice. A default install sends no conversation text to a hosted model.
- **Nine hardware layouts** for NVIDIA, Apple Silicon and AMD (Vulkan), from a 12 GB E4B setup to
  the 12B on 24 GB, including two-GPU splits. Auto mode picks only a layout marked tested.
- **A web page** in six visual styles with a settings drawer, a voice picker, personas, a wake word
  and a `/debug/` page.
- **Built-in tools:** the time, notes, lists and to-dos, a counter, a stopwatch, unit
  conversion, a calculator and dice.
- **Nineteen plugins, all off until enabled:** Home Assistant, iCloud calendar, places and transit,
  weather, web search, long-term memory, timers, thinking sounds, voice moods, persona and voice switching,
  go-away sleep, Obsidian notes, a system check, Tailscale serving, Claude Code, Fireworks, Hermes
  Agent and self-improvement. Each plugin's README lists what it contacts and which secrets it
  needs.
- **Your own app:** OpenAI's GPT-Live protocol on a WebSocket, with a complete one-file example
  client.
- **Live settings:** the drawer changes the voice, persona and audio levels without a restart, and
  reports which plugin abilities are switched on to the model.

### Security

- The page and API bind `127.0.0.1` by default and require an access key of at least 24 characters.
  The drawer and its actions are behind the key; an open mode is refused unless the server listens
  on loopback only.
- Plugins are disabled unless enabled. Home Assistant refuses locks, alarm panels, covers, valves
  and scripts unless their device type is explicitly allowed (a switch wired to a garage opener is
  not refused; see [SECURITY.md](SECURITY.md)); the Tailscale plugin never uses
  Funnel. See [SECURITY.md](SECURITY.md).
- The page, the voice sockets and the live API answer only to this server's own host names
  (`localhost`, `127.0.0.1`, `[::1]`, `ui_host`, and `[access] allowed_hosts`), which stops a website
  from using them through DNS rebinding.

### Documentation

- A plain-language configuration reference covering every option, with defaults, symptoms, trade-offs
  and examples, an example `nova.toml` and `secrets.env`, a voice guide, installation notes for
  NVIDIA, macOS and AMD, and a configuration-coverage test.
- [Licences](README.md#licences) explains which parts are open and which are not: Nova's code is
  Apache 2.0; Breeze TTS 2's weights and the audio they generate are research and non-commercial
  only; Pocket TTS is CC-BY-4.0 with use restrictions; the shipped voices are Kokoro-82M-derived
  and Apache 2.0.

<p align="center">
  <img src="assets/brand/nova-icon.svg" alt="Nova logo: three linked stars and a nova" width="112" height="112">
</p>

<h1 align="center">Nova</h1>

<p align="center">
  A voice assistant that runs on your own hardware and is fully extensible via plugins.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-blue"></a>
  <img alt="Python 3.12 or later" src="https://img.shields.io/badge/python-3.12%2B-blue">
  <img alt="Platforms: Linux and macOS" src="https://img.shields.io/badge/platforms-Linux%20%7C%20macOS-lightgrey">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#hardware">Hardware</a> ·
  <a href="#plugins">Plugins</a> ·
  <a href="#documentation">Docs</a>
</p>

Nova is a full-duplex voice assistant built on [Speakrail](https://github.com/speakrail/speakrail).
You can talk over it and it stops, say "mm-hmm" and it keeps going, or pause mid-sentence without
being cut off. Speech recognition, the language model and the voice all run on your machine. Home
control, calendar, web search and memory are plugins.

<!-- screenshot: the voice page, constellation style -->
<img width="1396" height="789" alt="image" src="https://github.com/user-attachments/assets/2233bf05-4794-4d8e-b20d-edfc777edd8b" />


## Why Nova

Turn-taking is learned: a small head on the speech recogniser says every 80 ms whether you are
speaking, finished, pausing or just backchanneling. The language model makes one decision per
event: speak, listen, interrupt, yield or interject.

A default install sends no conversation text to a hosted model. The [plugin table](#plugins) shows
what each plugin contacts.

The model is small, a 12B Gemma or smaller, and the rest is built around that. Tool results, errors
and prompt facts keep one fixed shape per outcome, so the model behaves the same way each time. The
rules are in [docs/DESIGN.md](docs/DESIGN.md).

## Features

| Area | What you get |
| --- | --- |
| Conversation | Interruptions, backchannels and pauses; a reply that starts before your turn is confirmed; listening notes for long or corrected requests |
| Built-in tools | The time, notes, lists and to-dos, a counter, a stopwatch, unit conversion, a calculator and dice |
| Wake word and identity | An optional wake word; the assistant's name, persona and voice are settings |
| Dictation (off by default) | Hold a key, speak, and tidied-up text is typed into the window you are working in; ask about highlighted text and Nova reads, rewrites or explains it ([how](#dictation-and-selection-actions)) |
| Web page | The voice page in six visual styles, a settings drawer and a `/debug/` page |
| Plugins | Home Assistant, iCloud calendar, places and transit, web search, long-term memory, timers, hand-offs to agents ([all of them](#plugins)) |
| Your own app | OpenAI's GPT-Live protocol on a WebSocket, with a one-file example client |
| Two GPUs | Each engine stays on one card; a config can put one engine on the second |

## How it works

```mermaid
flowchart LR
    page["Browser page<br/>mic and speaker"] <-- "audio over /ws" --> harness["Harness<br/>Python, nova_core"]
    harness -- "your audio" --> asr["Speech recognition<br/>Voxtral Mini 4B Realtime<br/>+ turn-taking head<br/>audio.cpp"]
    asr -- "words and turn state<br/>every 80 ms" --> harness
    harness <-- "one decision per event,<br/>then the reply" --> llm["Language model<br/>Gemma 4 12B or E4B<br/>+ Speakrail LoRA<br/>vLLM, llama.cpp or MLX"]
    harness -- "reply text" --> tts["Voice<br/>Breeze TTS 2 or Pocket TTS"]
    tts -- "speech" --> harness
    harness <-- "tools" --> plugins["Plugins"]
    plugins -.-> outside["Outside services"]
```

Each engine runs as its own process. A setup is a config file that picks which engines run and
where: vLLM in Docker on NVIDIA, llama.cpp on AMD, MLX on a Mac. Plugins talk to the harness
through the plugin API. Upstream's [nova_core/README.md](nova_core/README.md#how-it-works) goes into
the turn-taking head, speculation and listening notes.

## Hardware

| Setup | For | Models | Peak memory | Status |
| --- | --- | --- | --- | --- |
| `nvidia-12b-24gb` | NVIDIA, 24 GB and up | 12B, Voxtral q8, Breeze (non-commercial) | 22.9 GB | tested |
| `nvidia-e4b-16gb` | NVIDIA, 16 GB and up | E4B, 128k context, Voxtral q8, Pocket on the CPU | 13.8 GB | tested |
| `nvidia-12b-24gb-highctx` | NVIDIA, 24 GB and up | 12B, 128k context, Voxtral q8, Pocket on the CPU | 22.7 GB | experimental |
| `nvidia-e4b-12gb` | NVIDIA, 12 GB and up | E4B, 48k context, Voxtral q4, Pocket on the CPU | 10.6 GB | experimental |
| `mac-e4b` | Apple Silicon, 16 GB and up | E4B on MLX, Voxtral q4, Pocket on the CPU | 10.7 GB | tested |
| `amd-12b-48k` | AMD on Linux (Vulkan), 16 GB and up | 12B on llama.cpp, 48k context, no notes, Voxtral q4, Pocket on the CPU | 12.8 GB | experimental |
| `amd-e4b-48k` | AMD on Linux (Vulkan), 12 GB and up | E4B on llama.cpp, 48k context, Voxtral q4, Pocket on the CPU | 9.3 GB | experimental |
| `amd-e4b-48k-breeze` | AMD on Linux (Vulkan), 16 GB and up | E4B on llama.cpp, 48k context, Voxtral q4, Breeze (non-commercial) | 13.0 GB | experimental |
| `amd-nvidia-split` | AMD (Vulkan) 16 GB and up, plus an NVIDIA card | 12B and Breeze (non-commercial) on the AMD card, Voxtral q4 on audio.cpp's CUDA build on the NVIDIA card | 14.0 GB + 4.0 GB (estimates) | experimental |

Peak memory counts every process. Auto mode only picks a `tested` setup; an experimental one runs
when you name it. The NVIDIA and Mac setups and their measurements come from upstream Speakrail.
Latencies and the hardware each was measured on are in
[nova_core/configs/README.md](nova_core/configs/README.md).

You also need:

- On NVIDIA: x86_64 Linux, a recent driver, and Docker with the NVIDIA Container Toolkit.
- On a Mac: Apple Silicon and Apple's Command Line Tools (`xcode-select --install`).
- On AMD: Linux with the Mesa RADV Vulkan driver and a C++ build toolchain
  ([nova_core/docs/amd.md](nova_core/docs/amd.md#requirements)).
- Disk: 15-25 GB of models, plus about 35-50 GB of container images on NVIDIA. On AMD, about
  14-29 GB of models and room for the build trees.

## Quick start

On NVIDIA or a Mac, from the root of a clone of this repository:

```bash
nova_core/install.sh --source "$PWD/nova_core"   # checks the machine, asks which setup, downloads it
mkdir -p ~/.nova && cp config/secrets.example.env ~/.nova/secrets.env && chmod 600 ~/.nova/secrets.env
# edit ~/.nova/secrets.env: remove the # before SPEAKRAIL_ACCESS_KEY and give it a value of at least
# 24 characters (python3 -c 'import secrets;print(secrets.token_urlsafe(32))'); Nova won't start without one
speakrail doctor                                 # in a new shell, so speakrail is on your PATH
speakrail start
```

Then open the page it prints, `http://localhost:8080` by default. Browsers allow the microphone only
on `localhost` or over HTTPS, so if Nova runs on another machine, reach it through an SSH tunnel
([docs/install.md](docs/install.md#open-the-page)).

The installer copies `plugins/` into `~/.nova/plugins/`; each stays off until `nova.toml` enables it
([docs/install.md](docs/install.md#plugins-after-installing)).

## AMD (Linux, Vulkan)

There is no one-line installer on AMD. Make the checkout's Python environment, build llama.cpp and
audio.cpp for Vulkan and fetch the models first, following
[nova_core/docs/amd.md](nova_core/docs/amd.md). Then, from the root of the clone:

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e nova_core    # once: novactl's Python
mkdir -p ~/.nova && cp config/nova.example.toml ~/.nova/nova.toml && cp config/secrets.example.env ~/.nova/secrets.env && chmod 600 ~/.nova/secrets.env   # once: then put an access key in secrets.env
scripts/amd/novactl.sh doctor            # read-only: PASS/WARN/FAIL, each with its one fix
scripts/amd/novactl.sh install           # once: the engines' Python environments
scripts/amd/novactl.sh service-install   # once: the systemd user service
scripts/amd/novactl.sh up                # start
scripts/amd/novactl.sh verify --quick    # run the test tapes
```

The second command gives you the settings files; put an access key in `~/.nova/secrets.env` before
`up` ([how to make one](docs/install.md#first-look-the-page-without-a-gpu)). Nova then runs as
`nova.service` and starts with your session.
[docs/install.md](docs/install.md#amd-linux-vulkan) covers the service and its settings.

## Configuration

Nova reads one settings file, `<home>/nova.toml`, and keeps keys in `<home>/secrets.env`. The home
is `~/.nova` unless `NOVA_HOME` says otherwise. Start from the examples:

```bash
mkdir -p ~/.nova
cp config/nova.example.toml ~/.nova/nova.toml
cp config/secrets.example.env ~/.nova/secrets.env
chmod 600 ~/.nova/secrets.env
```

| Section | Holds |
| --- | --- |
| `[assistant]` | the name, persona, voice, home city, time zone and facts about your home |
| `[wake]` | the wake word, its spellings and timing |
| `[dictation]` | hold-to-dictate and the selection tools: both off until you turn them on |
| `[audio]` | how far the voice ducks while you talk; the echo filter |
| `[context]` | the largest conversation the model keeps |
| `[stack]` | the models folder, the page's address and port, the platform |
| `[logging]` | where finished sessions are saved, with or without audio |
| `[plugins.<name>]` | one table per plugin |

More in [docs/configuration.md](docs/configuration.md). Engine-level environment variables are in
[nova_core/README.md](nova_core/README.md#configuration).

## Dictation and selection actions

Both are **off by default**, because they type into other programs. They need a Wayland desktop
(written for Hyprland), the Nova page open and started (the page owns the microphone), and they work
only for the page on the computer Nova runs on, never for a phone or another computer.

**Dictation.** Hold a key, speak, let go: the words are cleaned up (no "um", your spoken
corrections applied, punctuation added, nothing added that you did not say) and typed at the cursor
of the focused window. While the key is held Nova does not answer you.

**Selection actions.** Highlight some text with the mouse and say "summarise this", "explain this" or
"rewrite this more formally". Nova reads the highlight and speaks the answer, or types the rewrite
over the highlight.

Install `wtype` for the best results (`pacman -S wtype`): it types straight into any window. Without
it Nova pastes through the clipboard (and puts your clipboard back); without Hyprland it can only
copy the text for you to paste. Selection actions also need `wl-clipboard`.

Turn them on in `~/.nova/nova.toml` and restart Nova:

```toml
[dictation]
enabled = true            # hold-to-dictate
selection_tools = true    # "rewrite this", "summarise this"
```

Then bind a key to `scripts/amd/novactl.sh dictate down` on press and `... up` on release. In
Hyprland's Lua config (`~/.config/hypr/hyprland.lua`):

```lua
local nova = "/path/to/nova/scripts/amd/novactl.sh dictate"
hl.bind("F10", hl.dsp.exec_cmd(nova .. " down"))
hl.bind("F10", hl.dsp.exec_cmd(nova .. " up"), { release = true })
```

or in the older `hyprland.conf` syntax:

```ini
bind  = , F10, exec, /path/to/nova/scripts/amd/novactl.sh dictate down
bindr = , F10, exec, /path/to/nova/scripts/amd/novactl.sh dictate up
```

`novactl.sh dictate` reads the access key from `nova.env` when there is one, and
`dictate down --raw` skips the cleanup and types your words as heard. Every setting is in
[docs/configuration.md](docs/configuration.md#dictation-and-selection-actions); what these features
can reach is in [SECURITY.md](SECURITY.md#dictation-and-selection-actions).

## Plugins

A plugin is a folder with a `plugin.toml` and a `plugin.py`, in `plugins/` of the clone or in
`<home>/plugins/`. To turn one on, add its table to `nova.toml`:

```toml
[plugins.timers]
enabled = true
```

`python -m speakrail plugin list` shows what was found and what is on.

These ship with the clone. The secrets go in `secrets.env`:

| Plugin | What it does | What it contacts | Hosted model | Secrets |
| --- | --- | --- | --- | --- |
| `calendar` | Reads calendars from an iCloud account. | *.icloud.com | no | `ICLOUD_APP_PASSWORD` |
| `home_assistant` | Controls and reads the house through Home Assistant: lights and devices, to-do and shopping lists, phone notifications, and spoken reminders. | your own Home Assistant server (the url setting), nothing else | no | `HA_TOKEN` |
| `claude_code` | Hands spoken tasks and questions to Claude Code, an AI agent that reads files and runs commands on this computer, with your logged-in Claude subscription. | Anthropic, through your logged-in Claude Code subscription | yes | none |
| `fireworks` | Answers ask_frontier, the assistant's question to a bigger, smarter model, with a model hosted on Fireworks; pay per use with your own key. | api.fireworks.ai, the Fireworks API (paid) | yes | `FIREWORKS_API_KEY` |
| `hermes` | Runs small background text jobs, such as summarising a long conversation, and, when enabled, spoken tasks for an agent on this computer and hard questions for a bigger model, through your own Hermes Agent; keeps hand-offs as Hermes sessions. | your Hermes Agent's model provider | yes | none |
| `memory` | Long-term memory for the assistant: facts it keeps, short summaries of earlier conversations, and the tail of the last one; with auto on, sends each finished conversation to the helper. | whatever fills the helper slot, when auto is on | no | none |
| `timers` | Named countdown timers that ring and are said aloud when they end; one that ends with nobody listening goes to the phone through the notify slot. | nothing | no | none |
| `system_check` | Quick read-only health checks of this Arch Linux machine: disk, memory, GPU, the assistant's own health, network and pending updates. | 1.1.1.1; your pacman mirrors (checkupdates) | no | none |
| `places` | Finds nearby businesses and plans trips around the home by transit, walking, driving or cycling (get_around), over OpenStreetMap services, or Google's when a key is set. | overpass-api.de; overpass.kumi.systems; overpass.private.coffee; maps.mail.ru; nominatim.openstreetmap.org; photon.komoot.io; router.project-osrm.org; routing.openstreetmap.de; the Transitous server of the transitous_url setting (api.transitous.org by default); places.googleapis.com, with GOOGLE_MAPS_API_KEY; mapstools.googleapis.com, with GOOGLE_MAPS_API_KEY | no | `GOOGLE_MAPS_API_KEY` |
| `web_search` | Searches the web for the model (free keyless endpoints by default, a SearXNG server as the fallback, Serper or Brave with a key), reads the top pages, and hands a research question off to dig deeper. | search.parallel.ai (backend keyless); mcp.exa.ai (backend keyless); api.keenable.ai (backend keyless); the SearXNG server of the searxng_url setting (127.0.0.1:8888 by default); the Firecrawl server of the firecrawl_url setting (127.0.0.1:3002 by default), which fetches the top result pages; google.serper.dev, with backend serper and SERPER_API_KEY; api.search.brave.com, with backend brave and BRAVE_API_KEY | no | `SERPER_API_KEY`, `BRAVE_API_KEY` |
| `self_improve` | Lets the assistant fix and change itself when you ask: a coding agent works on a git branch of this checkout in the background, an automatic gate checks the fix, and nothing is installed until you say yes. | nothing | no | none |
| `go_away` | Sends the assistant to sleep when you say go away, stop listening or go to sleep while the wake word is on: she finishes her reply, then waits for her name again. | nothing | no | none |
| `persona_switch` | Switches the assistant's persona by voice for the session: say switch to <persona> mode, or <persona> mode on, to pick any listed persona; switch back to normal mode brings your own persona back. | nothing | no | none |
| `voice_switch` | Switches the assistant's speaking voice by voice: say switch to <voice> voice, or use <voice> voice, to pick any voice the speech server lists; switch back to normal voice returns to the voice the settings give. | nothing | no | none |
| `voice_moods` | Lets the assistant start a reply with a mood tag such as [excited] or [whisper], which is never spoken or shown and makes that reply's speech sound that way (Breeze voices only). | nothing | no | none |
| `thinking_sounds` | Says one short filler such as "Hmm." while a slow reply is starting, from the voice's phrase cache. | nothing | no | none |
| `obsidian` | Reads and writes notes in an Obsidian vault, a folder of Markdown files on this computer: make a note, add to a note, read a note and search notes, only inside the folders you allow. | nothing | no | none |
| `tailscale` | Serves the assistant on your Tailscale tailnet over HTTPS, tailnet only, and trusts the logins you list as if they had the access key. Never Funnel: nothing is exposed to the internet. | nothing | no | none |
| `weather` | Current weather and a short forecast from Open-Meteo (free, no key), for the configured place, the assistant's `home_city`, or any city asked about. | api.open-meteo.com (forecast); geocoding-api.open-meteo.com (place names) | no | none |

`tests/test_readme_plugins.py` checks this table against each plugin's `plugin.toml`. Each plugin's
own README lists its settings. To write your own, copy
[plugins/_template/](plugins/_template/README.md). More in [docs/plugins.md](docs/plugins.md).

## Using Nova from your own app

Nova serves OpenAI's GPT-Live protocol on a WebSocket, `ws://127.0.0.1:8080/v1/live/sessions`.
[nova_core/examples/gpt_live_client.py](nova_core/examples/gpt_live_client.py) is a complete client
in one file; [nova_core/README.md](nova_core/README.md#using-it-from-your-own-app) shows how to run
it.

## Documentation

| Page | What it covers |
| --- | --- |
| [docs/install.md](docs/install.md) | Installing on NVIDIA and Mac, AMD and the service, opening the page, checks for a clone |
| [docs/configuration.md](docs/configuration.md) | Settings files, the drawer's restart, personas, moved settings, what leaves the machine |
| [docs/voices.md](docs/voices.md) | The five voices that ship with Nova, and making your own Breeze voice: rights, recording, cleaning, transcript, registering, reference length |
| [docs/plugins.md](docs/plugins.md) | How plugins are found, enabled and listed |
| [plugins/_template/README.md](plugins/_template/README.md) | Writing a plugin: the manifest, what you can register, testing |
| [docs/DESIGN.md](docs/DESIGN.md) | The design principles and the tests that check each |
| [nova_core/README.md](nova_core/README.md) | Upstream Speakrail: how it works, results, troubleshooting, updating |
| [nova_core/configs/README.md](nova_core/configs/README.md) | Every setup with its measured memory and latency |
| [nova_core/docs/amd.md](nova_core/docs/amd.md) | Building the AMD engines and fetching their models |
| [nova_core/platforms/README.md](nova_core/platforms/README.md) | Platform detection and which GPU each engine uses |
| [nova_core/docs/adding-a-config.md](nova_core/docs/adding-a-config.md) | Writing a setup, including one that spans two GPUs |
| [nova_core/docs/adding-an-engine.md](nova_core/docs/adding-an-engine.md) | Adding an engine |
| [nova_core/CHANGES.md](nova_core/CHANGES.md) | What Nova changed in Speakrail |

## Status and limits

- Nova is a work in progress, so expect rough edges.
- It's English only, one conversation at a time.
- Echo cancellation is the client's job. Browsers do it; a bare microphone and speaker on a device
  that doesn't will hear the assistant as you.
- The model is tuned for short spoken answers, so it follows written-format instructions (word
  counts, markdown) less well than base Gemma.

## Built on Speakrail

Nova is built on [Speakrail](https://github.com/speakrail/speakrail). The turn-taking models and the
harness in `nova_core/` are the work of the Speakrail authors. `nova_core/` is a modified copy of
Speakrail at commit `e9500d2950011613cdedb531d1bcb1009de03e5a`, under the Apache License 2.0.
See [NOTICE](NOTICE) for attribution and third-party licenses, and
[nova_core/CHANGES.md](nova_core/CHANGES.md) for what Nova changed. The [Licences](#licences)
section below lists every model and its terms.

## Licences

Nova's own code is under the [Apache License 2.0](LICENSE). The models Nova downloads keep their
own licences, and not all of them allow any use: this matters before you publish a voice, not only
before you run one.

| Part | Licence | Notes |
| --- | --- | --- |
| The code in this repository: Nova's own (`plugins/`, `scripts/`, `tests/`, and the additions in `nova_core/`) and the Speakrail-derived `nova_core/` | Apache License 2.0 | Use, change and redistribute it; keep the notices (Speakrail's are in `nova_core/NOTICE`). |
| Speech recognition: Voxtral Mini 4B Realtime | Apache License 2.0 | Mistral AI's model; the quantization is audio.cpp's. |
| Language model: Gemma 4 (E4B, or the 12B QAT build) | Apache License 2.0 | Google's Gemma 4 models are Apache 2.0, the E4B and the 12B (`google/gemma-4-12B-it-qat-w4a16-ct`, which the NVIDIA 12B layouts download) alike; NOTICE records both and links Google's licence page. |
| Voice: Breeze TTS 2 | BreezeBlue Research and Non-Commercial License | The weights **and the audio they generate** are for research and non-commercial use only. |
| Voice: Pocket TTS | Creative Commons Attribution 4.0 (CC-BY-4.0), with use restrictions | Attribution is required, and Kyutai's terms forbid harmful, deceptive or non-consensual voice use. |
| The five voices that ship | Apache License 2.0 | Synthetic speech rendered with Kokoro-82M, not recordings of people. |
| The Kripa and Lilex fonts in the web page | SIL Open Font License 1.1 | |

**The default voice stack is not all open.** The tested 12B setup (`nvidia-12b-24gb`) speaks with
Breeze TTS 2, as do the AMD Breeze layouts, and Breeze's licence covers the speech Nova produces,
not just the model file. From [NOTICE](NOTICE): "The weights and the audio they generate are for
research and non-commercial use only; commercial use needs a separate license from BreezeBlue."
The other layouts use Pocket TTS on the CPU instead: CC-BY-4.0 with use restrictions, where
attribution is required and Kyutai's model card forbids harmful, deceptive or non-consensual voice
use (NOTICE summarises its prohibited-use list).

The five shipped voices (`heart`, `ivy`, `michael`, `george`, `fenrir`) are Apache 2.0, as each
voice's `LICENSE-NOTE.md` says. Using one with Breeze does not change Breeze's licence: what Breeze
generates from it is still non-commercial.

### Choosing the speech engine

A layout names its speech engine in `[engines] tts`, for example `tts = "tts/breeze-docker"` in
[nova_core/configs/nvidia-12b-24gb.toml](nova_core/configs/nvidia-12b-24gb.toml). To swap it, set
the same table through a layout override in `nova.toml`:

```toml
[layout_override.engines]
tts = "tts/pocket-linux"
```

`engines` is one of the tables an override may set (see
[docs/configuration.md](docs/configuration.md#the-layout)). These are all the speech engines in
`nova_core/engines/tts/` today:

| Engine | Runs | Licence |
| --- | --- | --- |
| `tts/breeze-docker` | Breeze TTS 2 in a Docker image, on an NVIDIA GPU | Breeze: research and non-commercial only |
| `tts/breeze-cpp` | Breeze TTS 2 with a native Vulkan build, on Linux | Breeze: research and non-commercial only |
| `tts/pocket-docker` | Pocket TTS in a Docker image, on the CPU | CC-BY-4.0 with use restrictions |
| `tts/pocket-linux` | Pocket TTS with a native Linux build, on the CPU | CC-BY-4.0 with use restrictions |
| `tts/pocket` | Pocket TTS on macOS, on the CPU | CC-BY-4.0 with use restrictions |
| `tts/stub` | A tone for every request: tests, and a template for a new engine | None: it has no model |

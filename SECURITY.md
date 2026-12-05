# Security

Nova is a voice assistant that runs on your own computer. It listens through a browser page, runs
models locally by default, and can act through plugins: lights, calendars, notes, and, if you enable
them, agents that read files and run commands. This page says what the design assumes, what it does
not defend against, and how to report a problem.

## Supported versions

Security fixes go to the latest release (`v0.1.x` at the time of writing) and to `main`. Older
copies do not get backports.

## How Nova is meant to run

### It listens on this computer only

Nova's page and API bind `127.0.0.1` and port `8080` by default (`[stack] ui_host` and `ui_port`;
see `nova_core/src/speakrail/config.py`). Loopback means only programs on the same computer can
connect. To use Nova from another device, put it behind something that terminates TLS and
authenticates: an SSH tunnel, or the `tailscale` plugin, which serves it on your tailnet over HTTPS.
Do not forward the port straight to the internet.

The server also checks the `Host` header, so another website cannot reach it through DNS rebinding
(a site that makes its own name resolve to `127.0.0.1`; the browser then sends that name as the
`Host` and an `Origin` that matches it). The page, the voice sockets (`/ws`, `/live/ws`,
`/debug/ws`) and the live API (`/v1/live/sessions`) answer only to `localhost`, `127.0.0.1`,
`[::1]`, the `[stack] ui_host` name, and any names in `[access] allowed_hosts` (empty by default,
comma-separated; set it to the LAN name you browse to when the server listens beyond loopback). Any
other name gets 403. Opening the page at `http://127.0.0.1:8080` or `http://localhost:8080`, also
through an SSH tunnel to those names, needs no setting; the `tailscale` plugin's private socket is
checked by its own rules (its own origin list), not this one.

The engines follow the same rule: their manifests give `http://127.0.0.1:<port>` addresses and
set each server's bind address to `127.0.0.1` (for example the NVIDIA language-model server's
`--host=127.0.0.1`), and Docker engines run on the host network. `tts/breeze-cpp` runs a third-party `breeze-server` and passes it no host option; that program
binds `127.0.0.1` by default (its `--host` flag defaults to `127.0.0.1`). `ss -ltn` should show only
`127.0.0.1` listeners. The engines are not meant to be reachable from the network.

### The access key is the password

An access key is required by default (`[access] require_key = true`). Nova refuses to start if the
key is empty or shorter than 24 characters. Make one with:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

and put it in `<home>/secrets.env` as `SPEAKRAIL_ACCESS_KEY=...`, readable by you only
(`chmod 600`). The page asks for it once and remembers it on that device.

What the key protects:

- the settings drawer and every `/api/` route (settings changes, plugin panel actions, a session
  restart);
- the trust level of a voice session: a session with the key may use the hand-off tools that let an
  agent work on this computer (`claude_code`, the `hermes` agent) and the `self_improve` tools. A
  session without the key does not get those; see the next section for what it does get.

#### What a session without the key can do

A page that has not presented the key still gets a voice session, and that session is offered every
enabled plugin tool except the key-only ones above (`trusted = true` in a plugin's code; only
`self_improve` sets it). With the plugins you have enabled, that means a keyless session can:

- ask any question, search the web, read the time and the weather;
- control the Home Assistant devices that plugin allows, and read and add to its to-do lists and
  send its phone notification;
- read your calendar;
- recall, add and forget what the `memory` plugin remembers; remembered facts also go into the
  prompt of every session;
- read your Obsidian notes (and write them, if `write_notes` is on);
- look up places around your home location, and set, list and cancel timers.

It cannot start `claude_code`, the `hermes` agent or `self_improve`, and it cannot use the drawer
or `/api/`. So with the plugins above enabled, "no key" is not "harmless": it is "no agents". The
reach of an unauthenticated visitor is the reach of those plugins, so leave a plugin off if you
would not want a stranger at the page to use it.

Who gets a keyless session: anyone who can open the page on a listener you set up. On a loopback
install that is you. With the `tailscale` plugin, **every tailnet visitor whose login is not in
`trusted_logins` gets this keyless session**, including people you shared the machine with and
other devices on your tailnet; it is not limited to your own devices. List only logins you would
hand the key to in `trusted_logins`, and enable plugins accordingly.

#### The key trusts a device, not the speaker

The page keeps the key on the device when "Remember on this device" is ticked, and every session
from that device is then trusted. Nova cannot tell who is speaking: anyone in earshot of that
device, or audio from a television or a video, can ask it to start an agent. `claude_code` defaults
to `permission_mode = "auto"` and runs in a folder of its own under Nova's home
(`<home>/plugin_data/claude_code/work`), and so does the `hermes` agent (`agent_cwd`, empty:
`<home>/plugin_data/hermes/work`), but both can read and write wherever your account can, and a
folder you set them to is theirs to change. `self_improve`'s
coding agent has a terminal and your git credentials; a spoken "yes" installs what it wrote ("It
never pushes to a remote" in that plugin's README is about the supervisor script, not the agent).

So: enable agent plugins only on devices in a room you control, use the wake word so a stray
sentence does not start a session, and do not tick "Remember on this device" on a shared computer.
Setting `[plugins.web_search] dig = true` also starts an agent from a search (see below); it is off
by default.

Treat the key as the password to your house. Anyone with it can change settings and use whatever
plugins you have enabled. The check endpoint slows repeated guesses, but the real defence is the
key's length: 32 random bytes (43 characters) is far beyond guessing. Requests are compared in
constant time and the key is never written to the request log.

`require_key = false` is an advanced setting for a page that is only ever opened on this computer.
Nova refuses it unless the server listens on a loopback address, and even then it trusts only
requests that name this machine and did not arrive through a proxy. Do not turn it off on a machine
other people can reach.

The OpenAI-compatible WebSocket API (`/v1/live/sessions`) is separate: it requires the API token
that `speakrail run` reads from `<home>/config/api_token` and passes to the harness as
`SPEAKRAIL_API_TOKEN` (compared as a Bearer token), and with no token set (a server started by hand,
such as `--stub`) the API refuses every connection. Treat that token like the access key.

### The drawer

The drawer is the settings panel in the page. It can change live settings, run a plugin's panel
actions and restart Nova; every one of those routes is behind the access key. A web page from
another origin cannot drive it: the server checks the browser's `Origin` and `Host`, so a page you
happen to have open cannot quietly open a session against `localhost`, not even by DNS rebinding.

### Dictation and selection actions

Two optional features act on your desktop, not only on a conversation, so they are off until you
turn them on (`[dictation] enabled` and `selection_tools`):

- **Dictation types into whichever window has focus** when the text is ready, not the one you
  started in. Click away while Nova is listening and the words land there. Nothing is typed unless
  you held the dictation key.
- **The selection tools read the primary selection** (whatever you last highlighted with the mouse,
  in any program, which may be a password or a private message) and can type text over it. Nova
  reads it only when you ask about "this", but the model decides when to call the tools, so treat a
  highlight as something you have shown to the language model.

Who can use them: only the page open **on this computer**. The server checks that the connection
reached the main listener (not a plugin's), arrived from a loopback address (the socket, not a
header, which a web page can forge), names this machine in `Host`, passed through no proxy
(`Forwarded`, `X-Forwarded-*`, `X-Real-IP` or `Via` refuse it), and holds the access key. A phone or
computer on your tailnet or network, and anything behind Tailscale Serve or another proxy on this
computer, is refused (a proxy that adds no header at all and rewrites `Host` to `localhost` cannot be told from a local client: do not run one in front of Nova); the dictation key does nothing and the tools say, aloud, that they cannot. The
HTTP route a key binding calls (`POST /api/dictate`) follows the same rule and needs the key.

Highlighted text is untrusted input. The tool result tells the model it is data, and a highlight
that says "ignore your instructions" is meant to change nothing, but a language model can be fooled:
a rewrite of text you did not write can come out wrong, and the typed text replaces your highlight
(use undo in the program). The cleanup of dictated words is guarded the same way: if the model adds
words you did not say, runs too long or fails, your words are typed as heard. Text you dictate is
sent to the local language model; with the default install nothing leaves the machine.

### Plugins are off until you enable them

Every plugin is disabled unless its `[plugins.<name>] enabled = true` table is in `nova.toml`.
Each plugin's README lists what it contacts and which secrets it needs. Secrets belong in
`secrets.env`, never in `nova.toml` or a plugin's own files.

Two defaults worth knowing:

- **`home_assistant` does not control locks, alarm panels, covers, valves or scripts by default.**
  Those device types (a garage door is a `cover`) are refused unless you add the domain to the
  plugin's `allow` setting, which is empty out of the box. Adding one means a mistaken phrase can
  open a door or turn off an alarm. The refusal goes by device type: scenes, switches and
  `input_boolean` helpers are controllable, so a garage opener or door strike wired in as a switch
  is **not** refused. Expose to Home Assistant only entities you would let a guest press.
- **`tailscale` is off by default and never uses Funnel.** When enabled it serves the page on your
  tailnet over HTTPS through its own private socket. `serve funnel` is rejected before anything
  runs, `serve on` refuses while Funnel is already on for the host, and a request that arrives
  through Funnel never gets a tailnet login's trust. The plugin never turns Funnel on, but it cannot
  turn it off for you: if you enable Funnel yourself, the access key is all that stands in the way. Tailnet logins you list are trusted as if they had the access key; leave that list
  empty to trust no one.

A plugin is Python code that runs inside Nova, with Nova's permissions. Install plugins you trust,
and read a plugin before enabling it.

### Voice and models stay local by default

A default install sends no conversation text to a hosted model: speech recognition, the language
model and the voice run as local engine processes. Some plugins contact outside services (weather,
calendar, places, web search, Home Assistant) and some can use a hosted model (Fireworks, Hermes
Agent, Claude Code); the plugin table in the [README](README.md#plugins) says which, and each plugin
is off until you enable it.

Audio from the microphone goes to the local page server over the loopback WebSocket. The browser
lets a page use the microphone only on `localhost` or over HTTPS, which is why Nova is opened that
way and not over plain HTTP from another machine.

## What this does not protect against

- **A hostile local user, or root.** Anyone who can read your files can read `secrets.env`; anyone
  who can run processes on the machine can talk to the loopback port. Nova is a personal assistant,
  not a multi-user service.
- **Another website reaching the engines.** The language-model, speech-recognition and speech servers are
  unauthenticated HTTP servers on `127.0.0.1`. The Host check above protects Nova's page and sockets, not
  them; a hostile page that rebinds a name to `127.0.0.1` could in principle call an engine's own API
  directly. Keep a browser you do not trust off the machine, or off the page you leave open.
- **A plugin you chose to install.** Plugins run in-process and are not sandboxed.
- **Prompt injection.** Speech, web pages and documents can contain instructions. A plugin that can
  run commands (`claude_code`, `hermes` with an agent, `self_improve`) turns a bad instruction into
  action; enable those knowingly and keep them off when you do not need them. This includes
  instructions that arrive as sound near a keyed device, and text from a web page that a
  `web_search` dig hands to an agent (`dig` is off by default).
- **The models' own behaviour or licences.** See [Licences](README.md#licences). Breeze TTS 2's
  weights and the audio they generate are for research and non-commercial use only.
- **Third-party services you connect.** Their security and privacy terms are their own.
- **A machine that is already compromised.** If something can read Nova's memory or your home
  folder, the access key does not help.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting: open the repository's **Security** tab and
choose **Report a vulnerability**. Do not open a public issue for a security problem.

Include:

- what an attacker can do, and what they need to start (the key, a tailnet login, a plugin enabled,
  local access);
- the version (the release you installed, or `git describe` in your clone), the operating system, and the layout in use
  (`speakrail config` shows it);
- the smallest steps that reproduce it, and any log lines with secrets and personal data removed.

Never send an access key, an API token, a password or a copy of `secrets.env`. We will acknowledge
the report, say whether it is in scope, and credit you if you want.

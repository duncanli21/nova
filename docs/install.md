# Installing and running Nova

## First look: the page without a GPU

The page can be tried before any engine, model or graphics card is set up: stub mode serves the
same page and protocol with fake speech recognition, replies and speech. With Python 3.12, from the
root of a clone:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e nova_core
mkdir -p ~/.nova
cp config/secrets.example.env ~/.nova/secrets.env
chmod 600 ~/.nova/secrets.env
# Remove the # from SPEAKRAIL_ACCESS_KEY and give it a value of at least 24 characters:
#   python3 -c 'import secrets;print(secrets.token_urlsafe(32))'
.venv/bin/python -m speakrail.harness.server --stub
```

Open `http://127.0.0.1:8080/`; Ctrl-C stops it, and `--port N` or `--host H` listens elsewhere.
Nothing is downloaded and no GPU is used: the words and the voice are fake, so this checks the
page, not the assistant. A server started this way has no API token, so the GPT-Live API
(`/v1/live/sessions`) refuses every connection; only the page works.

## NVIDIA and Mac

The supported hardware and the install steps are upstream Speakrail's
([nova_core/README.md](../nova_core/README.md)). To install this tree instead of upstream, point the
installer at your clone. From its root:

```bash
nova_core/install.sh --source "$PWD/nova_core"
```

The installer checks the machine, lists the setups that fit with the memory each needs, and
downloads the one you pick into `~/.nova`. `--home DIR` or `NOVA_HOME` installs somewhere else.
`nova_core/install.sh --help` lists every option.

Before the first start, make the access key: copy `config/secrets.example.env` to
`~/.nova/secrets.env`, `chmod 600` it, and set `SPEAKRAIL_ACCESS_KEY` to at least 24 characters, as in
the first section. Nova refuses to start without one. Then open a new shell so `speakrail` is on
your PATH, run `speakrail doctor` (a read-only check), and `speakrail start`. `speakrail status`,
`speakrail logs`, `speakrail stop` and `speakrail doctor` do what they say.
[nova_core/README.md](../nova_core/README.md) has the rest of the `speakrail` command: updating,
rolling back, uninstalling and troubleshooting. (`speakrail doctor` is not the AMD check below: it
checks the setup auto mode would choose.)

### Plugins after installing

An install from a checkout copies the checkout's `plugins/` into the install's own
`<home>/plugins/`, beside any plugins you keep there, so they are there to enable; `_template`
stays in the checkout as the guide to copy. A downloaded install has no checkout to copy from, so
put each plugin you want into `<home>/plugins/` yourself. Either way a plugin is off until
`nova.toml` enables it ([plugins.md](plugins.md)).

## Open the page

`speakrail start` prints the page's address, `http://localhost:8080` unless `[stack] ui_port` or
`UI_PORT` says otherwise. Browsers allow the microphone only on `localhost` or over HTTPS, so if
Nova runs on another machine, reach it through an SSH tunnel:

```bash
ssh -L 8080:localhost:8080 your-gpu-box
```

The page's drawer has the audio levels, wake word, persona, new conversation, restart, the engines
and the plugins' panels. `http://localhost:8080/debug/` shows what the system sees and decides:
turn-head probabilities, every decision, per-turn latencies.

## AMD (Linux, Vulkan)

Here the engines run on the GPU, so build llama.cpp and audio.cpp for Vulkan and fetch the models
as [nova_core/docs/amd.md](../nova_core/docs/amd.md) describes; it also needs the `.venv` below.
Then, from the root of the clone:

```bash
python3.12 -m venv .venv                    # once: what the novactl commands run
.venv/bin/pip install -e nova_core          # once: the package and its dependencies
mkdir -p ~/.nova                            # once: Nova's home
cp config/nova.example.toml ~/.nova/nova.toml
cp config/secrets.example.env ~/.nova/secrets.env
chmod 600 ~/.nova/secrets.env               # then set SPEAKRAIL_ACCESS_KEY in it (24+ characters, see the first section)
scripts/amd/novactl.sh doctor               # read-only: is this machine ready?
scripts/amd/novactl.sh install              # once: the engines' Python environments
scripts/amd/novactl.sh service-install      # once: the systemd user service
scripts/amd/novactl.sh up                   # start
scripts/amd/novactl.sh verify --quick       # run the test tapes
```

`doctor` starts nothing and needs no sudo. It checks Python and the `.venv`, `nova.toml` and the
layout it names, every build and model file the layout's engines need, each GPU with its driver
and runtime (Vulkan, or CUDA on an NVIDIA card), the free VRAM against the layout's peak, the
access key, the ports, and the Breeze voices when the layout uses Breeze. Each WARN or FAIL line
carries the one step that fixes it; it exits 1 while anything failed, so fix what it says and run
it again before `up`.

`install` needs `uv` and the network. `up` refuses to start on a busy GPU or while a game is
running unless you pass `--force`. `verify --quick` plays the test tapes through the whole stack
with the agents faked and Google off; calendar and web search stay real.

### The service

Nova runs as `nova.service` under `systemd --user`. You control it with novactl (`up`, `down`,
`restart`, `status`, `logs`), and `systemctl --user` works too. The server's own lines are in the
journal. It restarts when the server stops with an error, but not after a busy-GPU refusal. A
failed engine is reloaded from the Engines menu.

It starts with your user session; `novactl.sh autostart off` keeps Nova down until you run `up`. To
run live from another checkout, run `service-install` from there.

`--config NAME` picks a config. `--cpu` picks the CPU builds and skips the VRAM check, but not the
game check. Breeze has no CPU build. A bare `up` runs the `layout` of `nova.toml` if it names one, else repeats the last good one.

The service doesn't see your shell's variables, so its settings go in `$NOVA_HOME/nova.env`. Its
PATH is `$NOVA_HOME/bin`, `~/.local/bin`, then the user manager's, and nova.env can set more. The
drawer's Restart runs `novactl.sh restart` from the checkout you installed from; an install without
that script shows Restart disabled, with the reason, until you set `SPEAKRAIL_RESTART_CMD` (see
[restart_cmd](configuration.md#restart_cmd--speakrail_restart_cmd)). `novactl.sh help` lists the
rest.

## Checks

To run the checks on a clone, from its root:

1. `scripts/install_hooks.sh --generic-only` installs a commit hook that refuses keys and tokens.
   You need the flag because the maintainer's hook also reads a private pattern file that isn't
   published.
2. Make a Python 3.12 virtual environment in `.venv` with the package (`pip install -e nova_core`)
   and `pytest` in it. `scripts/check.sh` also needs `uvx` to fetch the linter.
3. Set `SPEAKRAIL_TOKENIZER_DIR` to the folder with the model's tokenizer files, then run
   `scripts/check.sh`.

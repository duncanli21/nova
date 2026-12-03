# Contributing to Nova

Thanks for helping. Bug reports, plugin ideas, documentation fixes and code are all welcome.

- For a security problem, do **not** open a public issue: follow [SECURITY.md](SECURITY.md).
- For a large change or a new plugin, open an issue first so we can agree on the shape before you
  spend time on it.
- Be kind. Assume the other person is trying to make the assistant better.

## Development setup

You need Python 3.12 or later (the version in `nova_core/pyproject.toml`), git, and about 15 MB of
disk for the test tokenizer. You do **not** need a GPU, the models or Docker to run the checks: the
tests stub the GPU probes and use fake engines.

```sh
git clone <this repository>
cd <the clone>
python3.12 -m venv .venv
.venv/bin/pip install -e ./nova_core pytest
.venv/bin/pip install uv          # scripts/check.sh fetches the pinned ruff through uvx
scripts/install_hooks.sh --generic-only
```

`scripts/install_hooks.sh` installs the commit hook that refuses keys and tokens. The flag is
needed because the maintainer's hook also reads a private pattern file that is not published.

### The test tokenizer

Some tests render the model's chat template and tokenize text, so they need the tokenizer files
even though no model runs. Point `SPEAKRAIL_TOKENIZER_DIR` at a folder holding `tokenizer.json`,
`tokenizer_config.json` and `chat_template.jinja`. A normal install puts them under
`<home>/models/speakrail-gemma/tokenizer`; without an install, fetch the three files from the public
tokenizer repository at the revision the layouts pin (see the "Fetch the test tokenizer" step in
[.github/workflows/ci.yml](.github/workflows/ci.yml)).

## Running the checks

From the repository root:

```sh
SPEAKRAIL_TOKENIZER_DIR=/path/to/tokenizer scripts/check.sh
```

That is the same command CI runs. It does, in order:

1. `ruff check` and `ruff format --check` with the version pinned in the script, over the whole tree
   and separately over Nova's own files inside `nova_core/` (which the root run excludes as
   upstream's);
2. `scripts/scrub_check.sh --tree --generic-only`, the privacy and secret scan;
3. `scripts/import_rules.py`, which enforces the dependency direction (core never imports a plugin;
   plugins import only `speakrail.plugin_api`, the standard library and third-party packages);
4. `pytest` over `tests/`, `nova_core/tests/` and each plugin's tests, with the files that start
   real engines ignored and the tape test deselected.

While you work, run only the files you touched:

```sh
PYTHONPATH=nova_core/src .venv/bin/python -m pytest tests/test_your_file.py -q
```

Never run `pytest tests nova_core/tests` on its own: some upstream test files start real engines.
Use `scripts/check.sh`, or name the files.

The GPU tests need no card: `nova_core/tests/conftest.py` replaces the GPU probe for every test, and
a test that must run the real one opts out with `@pytest.mark.real_for_host`. The page tests that
need Node are skipped when `node` is not installed.

## The privacy scan

`scripts/scrub_check.sh` fails on a secret-shaped string and on anything in the maintainer's private
pattern file. In a public clone, run it with `--generic-only`; the commit hook does that for you.
It never prints the matched text, only `path:line` and a pattern id.

What must never be committed:

- keys, tokens, passwords, private keys or a real `secrets.env` (the file is git-ignored);
- personal or household names, home folder paths, hostnames, IP addresses or tailnet names;
- measured latencies or memory figures from your own machine in code, tests or docs. Use neutral
  examples ("AMD Radeon Example", `0000:01:00.0`) and put measurements only where a layout's
  evidence block asks for them.

Check a branch before you push:

```sh
scripts/scrub_check.sh --range origin/main..HEAD --generic-only
```

## Documentation rule

Every user-settable option — a `nova.toml` key, an environment variable, a drawer control, a plugin
setting — is documented in [docs/configuration.md](docs/configuration.md) (plugin settings may live
in the plugin's own README, linked from that page). Each entry says, in plain words:

1. its name and where to set it, and which place wins;
2. what it does, for someone who is not an engineer;
3. its default, allowed values and units;
4. the symptom that means you should change it, and which way to move it;
5. the trade-off;
6. an example;
7. whether it is advanced, and why most people never need it.

`tests/test_docs_config.py` fails when a `Config` field, `nova.toml` key, drawer setting or plugin
setting is missing from the docs, and when `config/nova.example.toml` does not carry every key at
its default. Keep the example file's one-to-three-line comments pointing at the matching section.

## Plugins

Read [docs/plugins.md](docs/plugins.md) for how plugins are found, enabled and listed, then copy
[plugins/_template/](plugins/_template/README.md). A plugin imports only `speakrail.plugin_api`,
the standard library and third-party packages, and never another plugin. Its `plugin.toml` must
list what it contacts and which secrets it needs; its README must document every setting the same
way `docs/configuration.md` does.

## Commit style

- One logical change per commit, and the change passes `scripts/check.sh` on its own.
- Lower-case, imperative subject. Name the area first when it helps:
  `timers: survive a restart, announce missed ones once`. No `feat:` or `fix:` prefixes.
- Say why in the body when the subject cannot; comments in code say why, never what.
- Tests come with the behaviour they check. A bug fix names the failing case.
- Edits to files copied from upstream Speakrail stay minimal, keep the "Modified by the Nova
  project" notice, and get an entry in `nova_core/CHANGES.md` naming the file in backticks.
- Format with the project's ruff settings (line length 100). Do not reformat unrelated code in the
  same commit as a behaviour change.

## Pull requests

Fill in the pull request template: what changed and why, how you tested it, and whether the docs
changed. CI runs the same `scripts/check.sh` as your machine plus a secret scan of the pull
request's diff; both must pass. Keep the branch focused, and say in the description if you could
not verify something.

By contributing you agree that your work is licensed under the Apache License 2.0, like the rest of
Nova. You keep the copyright to what you wrote.

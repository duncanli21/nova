## What changed

<!-- A short description, and the reason. Link an issue when there is one. -->

## How it was tested

<!--
Paste the tail of `scripts/check.sh`, or say which test files you ran and what they cover.
Say plainly if something could not be verified (no GPU, no Mac, a service you do not have).
-->

## Docs

- [ ] Every new or changed user-settable option is documented in `docs/configuration.md` (or the
      plugin's README), and `config/nova.example.toml` carries it at its default.
- [ ] `CHANGELOG.md` is updated if a user would notice the change.
- [ ] Edits to files copied from upstream Speakrail keep the "Modified by the Nova project" notice
      and have an entry in `nova_core/CHANGES.md`.

## Checklist

- [ ] The change is one logical commit (or a small series) with a lower-case, imperative subject.
- [ ] `SPEAKRAIL_TOKENIZER_DIR=... scripts/check.sh` passes.
- [ ] No secret, key, token, personal name, home path, hostname or IP address is in the diff
      (`scripts/scrub_check.sh --range origin/main..HEAD --generic-only`).
- [ ] New behaviour has a test that fails without the change.
- [ ] I agree my contribution is licensed under the Apache License 2.0.

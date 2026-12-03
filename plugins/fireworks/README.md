# Fireworks plugin

Answers `ask_frontier`, the assistant's way to put a hard question to a bigger, smarter model, with
a model hosted on [Fireworks](https://fireworks.ai): GLM-5.3 Flash unless you choose another. It
fills the `frontier` slot. It is off until you enable it: the key alone no longer turns
`ask_frontier` on.

## What leaves your machine

Each question is one to three HTTPS requests to `api.fireworks.ai` (`hosted_model = true`), paid
per token with your own key. A request carries the question as the assistant wrote it, any context
it added, and the conversation so far as the speech recognition heard it. The key goes only in the
request's `Authorization` header: never in an answer, a log line or a record, and never into a
program Nova starts. Should the service echo a key the question was sent with, the answer the
assistant is given has `[key removed]` in its place, and the record `<FIREWORKS_API_KEY>`
elsewhere.

## Settings

In `<home>/nova.toml` under `[plugins.fireworks]` (the home is `~/.nova` unless `NOVA_HOME` says
otherwise); `NOVA_PLUGIN_FIREWORKS_MODEL` sets the same key and wins. The plugin is off until you
set `enabled = true`.

```toml
[plugins.fireworks]
enabled = true
model = "accounts/fireworks/models/glm-5p3-flash"
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `model` | `accounts/fireworks/models/glm-5p3-flash`; a Fireworks model's account path | The model that answers `ask_frontier`. Change it for another Fireworks model; the records give a cost only for the default model, whose prices Nova knows, and only tokens for any other. A model your account cannot use answers `could not reach the service`. |

The key is the secret `FIREWORKS_API_KEY`, in `<home>/secrets.env` or the environment. `plugin
list` shows the plugin as `skipped` with `the secret FIREWORKS_API_KEY is not set` when it is
empty. A key removed while Nova runs sends nothing: the question answers `could not reach the
service`.

This replaces the old `--frontier` switch and the old rule that a set `FIREWORKS_API_KEY` turned
`ask_frontier` on. While the key is set and nothing fills the `frontier` slot, Nova says so in
one start-up line that names the key (never its value) and this table.

## Limits and records

A question has three depths (`quick`, `standard`, `deep`) with their own reasoning effort, token
cap and time limit (90, 240 and 600 seconds) for each request. A busy service (429, 500, 502, 503
or 504) is tried again after 3 and then 6 seconds, at most three requests in all; a question
therefore takes at most 1809 seconds. A lost connection is one request: it is not tried again.
Cancelling a question, closing its session or a timeout sends nothing further. Every question
writes one line to `frontier_tasks.jsonl` in the plugin's data folder: the session it was asked
in (`asked_in`), the question, how it ended, any raw error text (which never reaches the model),
the tokens used and, for the default model only, the cost in US dollars (`usd`), at its prices of
2026-09-26 ($0.15 per million input tokens, $0.50 per million output tokens).

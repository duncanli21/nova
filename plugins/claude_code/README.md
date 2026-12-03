# Claude Code plugin

Lets the assistant hand spoken tasks and questions to [Claude Code](https://docs.anthropic.com/en/docs/claude-code)
on this computer: the `claude_code` tool, with `task_status` and `cancel_task`. It fills the
`agent` slot. It is off until you enable it, and even then only a session that presents the access
key (`SPEAKRAIL_ACCESS_KEY`, `?ck=` on the page) is offered the tool: Claude Code reads files and
runs commands on this computer.

## What leaves your machine

Each hand-off starts one headless `claude -p` run. It gets the task as the model wrote it, any
context it added, and the last 30 lines of the conversation as the speech recognition heard it.
Claude Code sends that, with whatever it reads on this computer while it works, to Anthropic
through your logged-in Claude Code subscription (`hosted_model = true`). The plugin holds no
credentials: every `ANTHROPIC_*` variable, `AI_AGENT`, every `CLAUDE*` variable, every
`NOVA_PLUGIN_*` variable and every secret core or a plugin names are removed from the environment
it starts with. If Claude hand-offs stop working after this, check whether you set
`ANTHROPIC_BASE_URL` or `ANTHROPIC_AUTH_TOKEN` for Claude Code; a login in Claude Code's default
folder is unaffected (one kept where `CLAUDE_CONFIG_DIR` points never reached it: that variable
is one of the `CLAUDE*` ones removed).

## Settings

In `<home>/nova.toml` under `[plugins.claude_code]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise); each key can also be set with `NOVA_PLUGIN_CLAUDE_CODE_<KEY>` (upper case),
which wins over the file. The plugin is off until you set `enabled = true`.

```toml
[plugins.claude_code]
enabled = true
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `command` | `claude`; a name on the server's `PATH` or an absolute path | The Claude Code executable. Set an absolute path when a launcher's `PATH` is short; a wrong path makes the plugin `skipped`, with no fallback to `~/.local/bin/claude`. |
| `model` | empty (the CLI's own default); a model name | The model Claude Code uses (`--model`). Name one to pick a cheaper or stronger model; a name the CLI does not know makes runs fail. |
| `permission_mode` | `auto`; a mode Claude Code accepts | Claude Code's permission mode (`--permission-mode`). A stricter mode asks more; `auto` lets it work unattended, which is why this plugin needs the access key. |
| `cwd` | empty (a folder of its own, `<home>/plugin_data/claude_code/work`, made when first needed); a folder path | The folder Claude Code works in. Point it at a project to let it work on that project; it can read and write whatever is in that folder, so name the narrowest folder you need. Empty keeps it out of your home folder. |
| `limit_s` | `900.0`; `1` to `3600` seconds | The longest one hand-off may run; it is stopped 30 s after this. Lower it to cap cost and risk, raise it for long jobs. |

`plugin list` shows the plugin as `skipped` when the executable named by `command` is not found
(there is no fallback to `~/.local/bin/claude`). A service started from a launcher usually has a
short `PATH`: set `command` to the absolute path then.

These replace the old server flags `--claude-model`, `--claude-mode` and `--claude-cwd`, and the
old `--claude` switch with `SPEAKRAIL_DELEGATE=claude`.

## Other plugins that can start it

With `claude_code` enabled, a hand-off can also begin without you asking for an agent. The
`web_search` plugin's `dig` setting (off by default) starts one for a thin search result or a
research question; leave it off unless you want that. See [SECURITY.md](../../SECURITY.md).

## Limits and records

A run over `limit_s` has its process group stopped and comes back as `timed out`; `cancel_task`
and stopping the server stop it the same way. Closing the page does not stop a hand-off: it
finishes, and the next page session that presented the access key is told it ended and hears its
answer when it asks; the Cancel button of its row in the drawer stops it, as `cancel_task` does.
However a run ends, even with an answer, what
Claude Code started in its process group is killed with it: SIGTERM, then SIGKILL a second later
to anything that ignored it; an answer counts once Claude Code has exited, and a program it left
holding its output is not waited for more than a second. Each conversation continues its own
Claude Code session (`--resume`) until `reset_chat`. Every run writes one line to `claude_tasks.jsonl` in the
plugin's data folder: the task, how it ended and any raw error text, which never reaches the model.

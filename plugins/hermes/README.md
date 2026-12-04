# Hermes plugin

With `session_handoff` or `session_frontier` set to `tracked` (the default), the task, its context and the last 30 lines of what was said are kept as normal Hermes sessions: listed with your own sessions, searchable by your later Hermes agents, and kept until you delete them. Set `hidden` to keep them out of your lists.

Lets the assistant hand small background text jobs to your own [Hermes Agent](https://hermes-agent.nousresearch.com/docs),
which answers them with a hosted model. Today that is one job: summarising the older part of a
long conversation instead of wiping it (the core setting `summarise`, off by default). It fills the
`helper` slot, so other plugins can ask it too. With `agent = true` it also answers the hand-off
(the `claude_code` tool): spoken tasks and questions for an agent on this computer, for a session
that presented the access key. With `frontier = true` it answers `ask_frontier`: a hard question
the assistant puts to a bigger model, one fresh Hermes run per question. It is off until you
enable it, and the hand-off and `ask_frontier` are off until you turn each on as well.

## What leaves your machine

Each job starts one headless `hermes chat` turn and sends the job's text on its standard input.
For a summary that is the older part of the conversation: what you and the assistant said, as the
speech recognition heard it. A hand-off sends the task, its context and the last 30 lines of the
conversation; a question sends the question, its context and the same 30 lines. Hermes passes it
to the model provider you configured in Hermes (the manifest says
"your Hermes Agent's model provider"; `hosted_model = true`). Nothing is sent except when a job or
a hand-off runs, and nothing is sent to any other host by this plugin. The plugin holds no
credentials: Hermes uses its own. Hermes' own session variables, every `NOVA_PLUGIN_*` variable and
every secret core or a plugin names are removed from the environment Hermes is started with.

A hand-off's Hermes may use the toolsets `agent_toolsets` names (by default the web, files in the
working folder, its own memory and skills): no terminal and nothing that waits for an approval.
A question's Hermes may use the toolsets `frontier_toolsets` names (by default the web only).
With `agent`, a code job another plugin starts (self-improvement) sends only its prompt and runs in
its folder with `improve_toolsets` (by default the terminal too), kept as `session_improve` says.

## Settings

Every setting lives in `<home>/nova.toml` under `[plugins.hermes]` (the home is `~/.nova` unless
`NOVA_HOME` says otherwise); each can also be set with `NOVA_PLUGIN_HERMES_<KEY>` (upper case),
which wins over the file. `enabled` is off until you set it. `plugin list` shows the plugin as
`skipped` when the executable named by `command` is not found.

```toml
[plugins.hermes]
enabled = true
agent = true
```

### Background jobs and the hand-off

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `helper` | `true` | Answers background text jobs such as summarising a long conversation. Set `false` to keep the plugin on and leave the job to another plugin, or to none; then a full conversation is wiped instead of summarised. |
| `helper_model` | `claude-haiku-5-5`; any model Hermes knows | The model that answers those jobs. Raise it when summaries are poor; a stronger model costs more and takes longer. |
| `agent` | `false` | Answers the `claude_code` hand-off (spoken tasks for an agent on this computer, for a session with the access key). Turn it on to give Hermes the hand-off instead of Claude Code; the agent can use the toolsets below on this machine, so treat it as giving a helper your login. |
| `agent_model` | empty (Haiku, then Sonnet on escalation); a model name | The hand-off's model; a model named in the task is used as said. Name a stronger model when Haiku cannot do the job; it costs more and is slower. |
| `agent_toolsets` | `web,file,session_search,memory,skills,todo` | The Hermes toolsets a hand-off may use. Remove one to reduce what it can reach (no `terminal` by default); add `terminal` only when you trust the tasks. More toolsets mean more power and more risk. |
| `agent_budget_s` | `300.0`; `0.5` to `1800` seconds | The longest one hand-off run may take; an escalation may take twice this, and it is stopped 30 s later. Raise it for long jobs; outside the range the hand-off stays off, the helper stays on, and the log names the setting and its range. |
| `agent_cwd` | empty (a folder of its own, `<home>/plugin_data/hermes/work`, made when first needed); a folder path | The folder a hand-off works in. Point it at a project to let the agent work on that project; it can read and write whatever is in that folder, so name the narrowest folder you need. Empty keeps it out of your home folder. |
| `improve_toolsets` | `terminal,file,web` | With `agent`, the toolsets a code job (self-improvement) may use. Change it only for self-improvement; more toolsets give the fixer more reach. |
| `improve_max_turns` | `60`; `1` to `200` | The turns a code job may take. Raise it for a bigger fix; outside the range the plugin does not load and the reason names the setting. |
| `improve_model` | empty (Hermes' own default) | A code job's default-tier model. Name one to control cost; a stronger model does more and costs more. |
| `improve_model_strong` | empty (Hermes' own default) | A code job's strong-tier model, for the harder part. Same trade-off as `improve_model`. |
| `stop_on_cancel` | `true` | When a tracked hand-off is cancelled, the server stops, or the run is killed, also ask Hermes to stop its turn, through Hermes' internals. Set `false` to leave that turn running; an orphaned turn can keep reading files and running tools. A code job's turn is always asked to stop. |
| `helper_python` | empty (the interpreter the `command` file names); an absolute path | The Python that sends the stop request. Set it when that detection fails; a wrong path turns the stop off, with a line at start. |
| `hermes_root` | empty (the folder the `command` file names); an absolute path | The folder Hermes is installed in, put first on that Python's path. Set it when detection fails; a wrong folder turns the stop off. |

### Ask the frontier

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `frontier` | `false` | Answers `ask_frontier` with one fresh Hermes run per question. Turn it on when you want hard questions answered through Hermes; with `fireworks` also enabled, the table first in `nova.toml` answers. It spends your provider's tokens. |
| `frontier_toolsets` | `web` | The Hermes toolsets a question may use. Add toolsets for questions that need files; more reach costs more and touches more. |
| `frontier_model` | empty (Haiku); a model name | The model an `ask_frontier` question uses, separate from `agent_model`. Name a stronger model for hard questions; it costs more. |
| `provider` | `anthropic` | Hermes' provider for the helper's, the hand-off's and `ask_frontier`'s models. Change it to a provider configured in Hermes; a provider Hermes does not have makes the jobs fail. |

### Process and sessions

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `command` | `hermes`; a name on the server's `PATH` or a full path | The Hermes executable, found once when the plugin loads. Set an absolute path when a launcher's `PATH` is short; a wrong path makes `plugin list` show the plugin skipped. |
| `session_handoff` | `tracked` or `hidden` | Whether a hand-off is kept as a normal Hermes session (listed, searchable, kept until you delete it) or hidden from your lists. Hidden is more private; tracked is easier to find and resume. A hand-off from a session that takes over no tasks is always hidden. |
| `session_frontier` | `tracked` or `hidden` | The same for an `ask_frontier` question asked from a page with the access key; any other asker's is always hidden. |
| `session_improve` | `tracked` or `hidden` | The same for a code job (self-improvement). Hidden or tracked, its turn is stopped on a cancel or a kill. |
| `session_helper` | `hidden` | The same for a background text job. Hidden starts Hermes exactly as before. |
| `session_title_prefix` | `{name}: ` | The start of a tracked session's title; `{name}` is the assistant's name. Change it to group sessions differently. The title continues with the task's start, id and minute, at most 100 characters; if Hermes finds it taken, the job runs once more as a hidden session and the log says so without the title. |

The values are held to the ranges above at load; a bad one names the setting, never its value.
Each key's own comment is also in the comments of `plugin.toml`. These settings replace the old
`SPEAKRAIL_HERMES_*`, `SPEAKRAIL_MEMORY_MODEL`, `SPEAKRAIL_FRONTIER*`, `SPEAKRAIL_CLAUDE` and
`SPEAKRAIL_DELEGATE=hermes` variables, which do nothing now ([DETAILS.md](DETAILS.md) maps each).

## Limits and records

A summary is given `summarise_timeout_s` seconds, a hand-off run `agent_budget_s`, a question 90,
240 or 600 seconds by its depth; past that, on a cancel or when the server stops, Hermes' process
group is killed, and its output is capped at 1 MiB a line and 16 MiB in all. Hand-offs are logged
to `claude_tasks.jsonl`, code jobs to `code_tasks.jsonl` (no prompt, no folder) and questions to
`frontier_tasks.jsonl` in the plugin's data folder. Cancelling a tracked hand-off (`stop_on_cancel`)
or any code job, hidden too, also asks Hermes' gateway to stop its turn, through Hermes internals;
without a way to stop them, code jobs are not served. On a page that presented the access key, a
tracked job's drawer row shows `hermes chat --resume <session>`, and while it runs, "running:
anything you type there waits until it finishes". A follow-up hand-off resumes the session of the
one before it until "start over". [DETAILS.md](DETAILS.md) has each in full, and the module map.

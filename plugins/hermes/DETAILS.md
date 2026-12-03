# Hermes plugin: details

How the plugin's jobs are bounded, stopped and kept, for the owner who wants the whole story; the
short version is in [README.md](README.md) and every setting is explained in `plugin.toml`.

## Old variables

These settings replace the old `SPEAKRAIL_MEMORY_MODEL` and `SPEAKRAIL_HERMES_PROVIDER`, for summaries and
for the memory plugin's jobs, and for the hand-off `SPEAKRAIL_CLAUDE` with
`SPEAKRAIL_DELEGATE=hermes`, `SPEAKRAIL_HERMES_MODEL`, `SPEAKRAIL_HERMES_TOOLSETS` and
`SPEAKRAIL_HERMES_BUDGET_S`, and for `ask_frontier` `SPEAKRAIL_FRONTIER=hermes` (now
`frontier = true`), `SPEAKRAIL_FRONTIER_TOOLSETS`, `SPEAKRAIL_HERMES_MODEL` (now `frontier_model`;
the hand-off's is `agent_model`) and `SPEAKRAIL_HERMES_PROVIDER`. The old variables no longer do
anything: with `SPEAKRAIL_FRONTIER=hermes` still set and `frontier` off there is no
`ask_frontier` at all (never the hosted one), and the start-up line names the variable with this
setting and the fireworks plugin's table, either of which answers `ask_frontier` now.

## Limits

A job is given `summarise_timeout_s` seconds; after that Hermes' process group is killed (a
helper process it started in a group of its own is not) and the job counts as failed. A failed
job changes nothing: a full conversation is wiped as if summarising were off. Jobs run at the
lowest processor priority and are never awaited while the assistant is speaking.

A hand-off run past `agent_budget_s`, or one whose output passes 16 MiB in all or 1 MiB on one
line, has its process group killed; cancelling the task does the same. However a job or a run
ends, even with an answer, what Hermes started in its process group is killed with it: SIGTERM,
then SIGKILL a second later to anything that ignored it. An answer counts once Hermes has exited;
a program it left holding its output is not waited for more than a second. The 16 MiB bounds the
output, not the memory: a run holds up to about three times that while its output is decoded. Its
log, `claude_tasks.jsonl`, is in the plugin's data folder.

A run's answer is its first result line, and nothing Hermes' output holds after that line
counts. A result line that says the run went well but has no text is an empty answer, which the
model is told as no usable answer: it is not a failure, so a hand-off does not go on to Sonnet
for it, and a question's record keeps the empty answer.

A question is given 90, 240 or 600 seconds by its depth (`quick`, `standard`, `deep`) and at most
8 turns; past the time, or when it is cancelled or the server stops, its process group is
killed the same way, and so is what it left running once it answered. Its output has the same
caps as a hand-off's (1 MiB a line, 16 MiB in all): past one, the model is told the question gave
no usable answer. Its answer is cut at 1500 characters, and a closing `Confidence:` line
becomes the result's `confidence`. Its log, `frontier_tasks.jsonl`, is in the plugin's data
folder.

## Stopping Hermes' turn

Cancelling a hand-off, stopping the server or running out of time stops Nova waiting for it and ends
the `hermes chat` client Nova started. That client hands the turn to Hermes' own background service
(its gateway), so work Hermes has already accepted may continue there. When a hand-off that ran as a
tracked session, and whose session Hermes had named, is cancelled (`cancel_task`, the drawer's
Cancel button), the server stops, or the run is killed at `agent_budget_s` or for its output's size
(the caps above), the plugin also asks the gateway to stop that session's turn, best effort: after
the client is ended it runs `stop_helper.py` with Hermes' own Python (`<python> -I stop_helper.py
--root <Hermes' install folder> <session id>`, in a process group of its own, with the hand-off's
scrubbed environment less `PYTHONHOME` and `PYTHONPATH`, given up after `stop.STOP_LIMIT_S` = 15 s).
The helper puts the install folder first on its path itself (`-I` leaves it off), then, as Hermes'
own command does, imports Hermes' `hermes_bootstrap` with the default home pinned, which makes
Hermes' dependencies importable. It only talks to a gateway that is already running (it reads one
with Hermes' own discovery, which never starts one), and prints one line; its reason goes to the
run's record as `stop` (`interrupted`, `no_turn`, `not_running`, `stale`, `refused`,
`error:<exception type>`, or Nova's own `timed_out`, `unreadable`, `not_started`), next to the
stopped session as `session_id`, and a reason that is not a stop is logged as `stop_failed`; each
stop's log line gives its cause in one word (`cancel`, `budget` or `output`) and names no task or
session. What the model hears is the same as before, and `cancel_task` answers before the stop is
asked for; the server's stop waits for it within its usual margin. A session's turn is asked to stop
once per run: a cancel while a kill's stop runs sees that stop through. A run that ends by itself,
answered or failed, ended its turn and is never stopped. When the Haiku run that goes on to Sonnet
was the one killed, its turn's stop runs while Sonnet's run does, and only the log says how it went:
the record is Sonnet's run's. Sonnet's answer is handed over only once that stop has ended, so a
hung helper can hold it up to about 16 s (`stop.STOP_LIMIT_S` and the kill after it). The stop asks
for whatever turn the session runs when the helper reaches the gateway: if the job's turn ended in
the half second or so before, and a turn the owner typed into that session (queued behind the job's)
has just started, it is the owner's turn that is interrupted. The window is narrow and only that
turn is lost, which the owner can send again; Nova never sees the job's own turn to tell the two
apart. Hidden runs (a guest's, a private asker's, `session_handoff = "hidden"`), `ask_frontier`
questions and a run whose session Hermes never named are not stopped this way. Background
delegations the turn already started are not stopped either.

The stop depends on Hermes internals, not a documented interface: the modules
`hermes_bootstrap`, `hermes_cli.gateway_runtime` (`discover_gateway_endpoint`,
`gateway_profile_home`), `hermes_cli.gateway_client` (`connect_gateway`, `GatewayRPCError`) and
`hermes_constants` (`get_hermes_home`), the gateway's `session.resume` and `session.interrupt`
calls, and the shape of the `hermes` command itself. So it may stop working after a Hermes
upgrade; the record then says `error:<type>` or `refused`, and a cancel behaves as before: the
turn may keep running.

`helper_python` names the Python to run the helper with and `hermes_root` the folder Hermes is
installed in. Each left empty is read from the first 16 KiB of the `command` file, which is read
and never run: the Python is the one its first line names when that is an absolute path to a
python; when the first line is `#!/bin/sh` (Hermes' own `hermes` is such a wrapper), it is the
program of the first line that starts with `exec `. The install folder is the single-quoted
absolute path of the file's first `sys.path.insert(0, '...')`, which Hermes' wrapper runs before
it imports anything; in the wrapper that line sits inside the shell's `'...'` string, so each of
its quotes is written `'"'"'`, and both quotings are read. A folder whose path holds a quote is
not found. When either is not found, the stop is off and a line at start names the setting to
set, never a path. `stop_on_cancel = false` turns the stop off for hand-offs. A code job's turn is
stopped either way (it would go on editing files), hidden or tracked: code.py reads the session id
of every run for its own stop, and only a tracked one (never a private asker's) is shown. With the
setting off that start line is not written. When neither way finds the Python and the folder, the
agent serves answers only (`purposes`), and a code job gets `{"error": "unsupported"}`.

## Closed pages, the drawer and follow-ups

Closing the page does not stop a hand-off or a question: it finishes, and the next page session
that presented the access key is told it ended and hears its answer when it asks; the Cancel
button of its row in the drawer stops it as `cancel_task` does (with the stop above). A question
asked from a page without the access key, or by an API client, is never handed on: when it finishes
after its session closed, its answer is dropped. Such a question always runs as a hidden Hermes
session, whatever `session_frontier` says, and no Hermes session id is ever shown to its asker.

On a page that presented the access key, the drawer row of a tracked hand-off or question shows
where its session opens, `hermes chat --resume <session>`, once Hermes has named the session.
While the job runs, the row also says "running: anything you type there waits until it
finishes": what you type into that session is queued and runs after the job's turn, and a later
follow-up from the assistant sees it. A hidden job's row shows neither.

A follow-up hand-off in the same conversation resumes the Hermes session of the one before it
(per model). After "start over" (`reset_chat`) the next hand-off starts a new Hermes session, as
the Claude Code plugin's does; a job still running finishes in its own and still reports.
A follow-up resumes only a session made with the same model, provider, toolsets and turn limit;
after a change it starts a new one ("settings changed" in the log). It never resumes a session
one of this server's running jobs is in. When Hermes refuses a resume (exit 2 or 3, before any
turn), the job runs once more in a new session, its log record says `resume_refused` (the
exit code), and the refused session is not resumed again. Up to 64 sessions, one per
conversation and model, are kept for resuming; past that the oldest goes.

## For plugin authors

`launch.py` starts Hermes with the toolsets, turn limit, model, provider, query file and extra
arguments the caller chooses; the helper's single turn, the hand-off's runs, the code jobs and the
questions are only the choices made in `helper.py`, `agent.py`, `code.py` and `frontier.py`.
`agent.py` sends a job whose purpose is "code" to `code.py`. `sessions.py` decides how each
job's Hermes session is kept (`profile`) and finds where it can be opened; `resume.py` keeps which
session a hand-off's follow-up resumes. `plugin.py` only checks the settings and builds the slots.

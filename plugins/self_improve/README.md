# Self-improvement plugin

Lets the assistant fix and change itself when you ask ("fix the timer", "be less sarcastic"):
`improve_yourself` files the request, `improve_status` and `improve_cancel` follow or stop it, and
`improve_install` installs a finished fix once you say yes. A coding agent works on each request
in the background, one at a time, on a git branch of its own in a worktree of this checkout; an
automatic gate checks the branch (forbidden files, a secret scan, the whole check); the assistant
then tells you what the fix does and asks before installing it. A personality change goes through
the same gate and question. It is off until you switch it on.

The coding agent is a code job on the `agent` slot: it needs a plugin there that runs code jobs
(the `hermes` plugin with `agent = true`). Each job is a tracked agent session you can open, never
a hidden one. Without such an agent a request fails with "no agent here can run code jobs".

The gate runs `check_command` (`scripts/check.sh` unless you change it) in the fix's worktree,
niced, within `gate_limit_s`, and a fix is offered only when it exits 0. It runs with the running
server's python and tokenizer, a temp home for each attempt (`jobs/<id>/gate_home-<attempt>`, so
neither the real home's programs nor the real assistant home are reached), stand-ins that refuse
for `hermes` and `claude` first on `PATH` (`standins/`), and uv offline on your real uv cache. A
stopped server kills the check with everything it started. The ruff version
the worktree's `check.sh` pins must already be in that cache: when it is not, the gate fails with
"ruff is not in uv's cache" (run the check once yourself to fill it). The check's output is in
`jobs/<id>/gate.log`.

The settings drawer has a "Self-improve" panel. Its first row is "live branch", with the last
sync's note and a "Sync with main" button, or, until you have run `setup` (below), "not set up"
with the command to run. Then come the last 8 jobs, newest first, each with its id,
status and age (and its agent session once known). A ready fix has Install and Decline buttons; a
queued, running or gating one has Cancel. Each button does what the matching tool does and needs
the page's access key, as every drawer button does.

## Setting up

The assistant fixes itself in a checkout of its own, not in the one you develop in: a linked
worktree on the branch `live` (setting `live_branch`), beside your checkout as `<checkout>-live`
(setting `live_dir`). Make it once, from your checkout:

```sh
python -m speakrail plugin run self_improve setup
```

It creates `live` from `main` (setting `base_branch`) if the branch is missing, and adds the
worktree; it never switches your checkout's branch, and refuses a path that is something else or a
live checkout with uncommitted changes. Then run the server from the live checkout. Until the server
runs from a checkout on `live` and saves sessions (core's `sessions_dir`), `improve_yourself` and
`improve_install` answer "self-improvement is not set up yet". A code fix also needs
`restart_command` and `status_command` set before it installs; a personality change does not.
With live run as the AMD service (`scripts/amd/novactl.sh service-install`, see the repository's
README), they are, run in the live checkout:

```toml
restart_command = ["scripts/amd/novactl.sh", "restart"]
status_command = ["scripts/amd/novactl.sh", "status"]
```

Under that service (`NOVA_SERVICE_UNIT`, which the unit sets) an install's or a sync's script
starts in a systemd scope of its own, `nova-improve-<id>-<time>` (`nova-improve-sync-<time>`),
through `systemd-run --user --scope`: stopping the service ends everything in its cgroup, and the
script must outlive the restart it runs.

Each fix is cut from `live` as `fix/<id>`.

Only a conversation that presented the access key has the four tools and hears what a job did; a
guest's conversation (no key) has neither, so a guest cannot file, follow, stop or install a fix.
A result that arrives with no keyed conversation open is said at the start of the next one, and
goes to the phone through whatever fills the `notify` slot.

## Installing a fix

When you approve a fix, `supervisor.sh` installs it, detached from the server. It runs from a copy
of the live checkout's committed code in the job's folder (`jobs/<id>/supervisor/`), so the reset
or rebase it does to the live checkout cannot change the script while it runs. It takes a lock (one
install at a time), waits until the assistant is idle, rebases the fix onto `live` if `live` moved
since the fix was cut (a conflict fails the job as outdated), merges it, runs `restart_command`,
then checks health: `status_command` exits 0 and no new `Traceback` appears in the server log.
When the new code is not healthy it resets `live` to the old head and restarts that. A
personality-only fix is copied into the persona folder with no restart.

- `restart_command` exiting 2 means "cannot start now" (the graphics card is busy, a game is
  running): it is retried every `restart_retry_s` seconds for at most `restart_retry_max_s`.
- The job ends `installed`, `rolled_back` (the old head started and is healthy) or
  `rollback_failed` (it is not running healthy, or `live` could not be reset to the old head: the
  push says so).
- An install stopped part way (a signal) goes back to the old head, starts it if a restart had
  begun and checks it: `failed` when it is healthy, else `rollback_failed`. An install that ends
  before its merge (another install or sync holds the lock, a command fails) puts the fix back to
  `ready`; so does the next approval of another fix when an install's script is gone without an
  outcome (killed outright). If that install got past its merge and `live` is not back on the
  head it recorded, its job becomes `rollback_failed` instead, and every approval is refused for
  as long as `live` is not back on that head: nothing installs on top of an unproven merge. Check
  `live`, then either reset it to that head (the next approval finds it and marks the job
  `failed`) or run `python -m speakrail plugin run self_improve settle <job> kept|reverted`:
  `kept` (live holds the job's merge) marks it `installed` "kept by hand", `reverted` (live is
  back on the recorded head) marks it `failed`; either clears the refusal, and while it stands a
  `sync` is refused the same way. `kept` checks only that the merge is in `live`: the server may
  still be running the code from before the merge (it was stopped before its restart), so restart
  it and check its health yourself. `settle` is refused while an install or sync runs.
- `preflight_command`, if set, runs after each idle check and must exit 0 before the install goes
  on; a refusal waits for the next idle. It runs while the assistant itself is running (its ports,
  its graphics memory), so a check that refuses then (such as a control script's `preflight`)
  never lets an install through.
- The script's children get none of the `NOVA_PLUGIN_*` variables: it reads the settings it needs
  from `jobs/<id>/supervise.env`, written at approval. So the `notify` plugin's settings and secret
  must be in `nova.toml` and `secrets.env`, not only in the environment; with no `notify` plugin
  the install log says `phone push skipped: no notify provider` and the install goes on.
- The supervisor script never pushes to a remote (the coding agent it runs has a terminal and the account's git credentials, which is why a spoken yes is the only gate: see [SECURITY.md](../../SECURITY.md)). Its log is `jobs/<id>/install.log`.

## Keeping live current

`live` carries your installed fixes on top of `main`. To bring in what is new on `main`:

```sh
python -m speakrail plugin run self_improve sync
```

It takes the same lock, waits until the assistant is idle, rebases `live` onto `main` and restarts
with the same health check and rollback as an install. The outcome is in
`<home>/plugin_data/self_improve/sync.json`: `current`, `synced`, `conflict` (live is left as it
was; the note names the installed fixes that touched the conflicting files, or `local changes`),
`rolled_back` or `rollback_failed`. Only `rollback_failed` goes to the phone. A sync while
another install or sync runs refuses at once (exit 3) and changes nothing; so does one that cannot
compare `live` with the base branch (a git error, not "behind"). A fix that was cut
before a sync is rebased onto `live` when it is installed.

The panel's "Sync with main" button starts the same sync in the background and answers at once
(its output is in `sync/sync.log`); it is refused while an install or sync runs and while a
stopped install waits to be settled.

The worker's prompt is `PROMPT.md`.

## Sorting

The coding agent sorts each fix: its report ends with three lines, `scope: repo` (a bug fix or a
feature anyone would want) or `scope: personal` (a tweak for this house only), `kind: bug` or
`kind: feature`, and `reason: ` with one line. The gate reads them only as the last three lines
of the report, in that order; anything else sorts the fix `personal`, `feature`, "not sorted". A
fix that changes only the personality text is always `personal`. The lines are never spoken; the
sort is kept in the job's `issue.json` and `result.json` and shown in the panel row. Every fix is
installed on `live` the same way, whatever its sort: nothing leaves the machine. The installed
fixes sorted `repo` are the proposals for the main repo:

```sh
python -m speakrail plugin run self_improve proposals
```

prints `<job_id>  <kind>  <reason>` for each, newest first, or `no proposals`.

With `confirm_sorting = true` the assistant says how it filed a ready fix ("I filed this as a fix
for everyone because ...") and asks whether that is right, and a fifth tool, `improve_sort`, lets
it change the scope (only the scope) of a ready fix when you say so. It is declared only with the
setting on, and only in sessions with the access key. An install never waits
for it; in this version the sort changes only the label.

## What it contacts

Nothing by itself. The coding agent contacts whatever its provider does; a push goes to whatever
fills the `notify` slot. No secrets.

## Settings

In `<home>/nova.toml` under `[plugins.self_improve]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise); each key can also be set with `NOVA_PLUGIN_SELF_IMPROVE_<KEY>` (upper case),
which wins over the file. The plugin is off until you set `enabled = true`. Every setting and its
default is also in `plugin.toml` and `config/nova.example.toml`.

```toml
[plugins.self_improve]
enabled = true
```

### Paths and branches

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `live_dir` | empty (`<checkout>-live` beside the checkout); a folder path | The live checkout a fix is installed into. Set it when live runs from another folder; pointing it at the wrong checkout installs into the wrong tree. |
| `base_branch` | `main`; a branch name | The branch the live checkout follows. Change it only if your live tree follows another branch; an unknown branch stops the update step. |
| `live_branch` | `live`; a branch name | The branch the live checkout is on; each fix is cut from it. Change it to keep live on another branch; an unknown branch stops the job. |
| `worktrees_dir` | empty (`<home>/plugin_data/self_improve/worktrees`); a folder path | Where the jobs' worktrees go. Set it to put large checkouts on another disk; each job takes disk space there. |

### Commands

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `check_command` | `["scripts/check.sh"]`; an argv list, no shell | The gate's tests, run in the fix's worktree. Point it at your own suite; a slower suite makes every fix take longer, a missing one blocks a fix. |
| `restart_command` | `[]`; an argv list, no shell | Restarts the assistant after an install. Empty leaves restarting to you; a wrong command can leave Nova stopped. |
| `status_command` | `[]`; an argv list, no shell | Reports the assistant's health after a restart. Set it so a failed restart is noticed and retried; a command that always fails holds installs. |
| `preflight_command` | `[]`; an argv list, no shell | Run before an install's merge; a refusal holds the install. Use it for checks that must pass on the live tree; it must not refuse while the assistant is running. |

### Timing and queue

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `restart_retry_s` | `60.0`; seconds | How often a refused restart is tried again. Lower it to recover sooner; a restart that keeps failing is retried more often. |
| `restart_retry_max_s` | `1800.0`; seconds | How long refused restarts are retried at most. Raise it for a slow machine; a long window delays giving up. |
| `queue_max` | `5`; a whole number | The most jobs that may wait or run at once. Raise it for many small fixes; more jobs take more disk and agent time. |
| `worker_limit_s` | `1500.0`; seconds | The longest one worker run may take. Raise it for big fixes; a runaway fix holds the queue longer. |
| `gate_limit_s` | `900.0`; seconds | The longest the gate's tests may take. Raise it for a slow suite; a stuck test holds the job. |
| `idle_quiet_s` | `120.0`; seconds | How long an awake session must be quiet before an install may restart the assistant. Raise it so installs never interrupt; a low value can restart mid-conversation. |
| `confirm_sorting` | `false` | Ask you to confirm how each fix is sorted before it is installed. Turn it on to approve every install; it adds a step to each fix. |

## Files

Jobs live in `<home>/plugin_data/self_improve/jobs/<id>/` (`issue.json`, `prompt.md`,
`result.json`, `gate.log`, `gate_home-<attempt>/`, and for an install `supervise.env`,
`supervisor/` and `install.log`), a sync's in `sync/`, the lock in `install.lock`, the outcomes
waiting for the next keyed conversation in `announce.json`, the gate's
stand-ins in `<home>/plugin_data/self_improve/standins/`, and the worktrees in
`<home>/plugin_data/self_improve/worktrees/` unless `worktrees_dir` says otherwise.

## Commands

`python -m speakrail plugin run self_improve <command>`, for the install script: `idle`, `mark`,
`announce`, `worker_idle`, `needs_restart`, `persona_install`, `scan`, `summary` and
`rebase_fix` and `sync_note`; for you: `setup`, `sync`, `settle` and `proposals`.

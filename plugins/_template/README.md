# Plugin template

A working plugin to copy: one tool, `say_hello(name)`, returning
`{"greeting": "Hello, <name>!", "say": ...}`, one load check, one event handler and one drawer
panel with an action. It contacts nothing. `plugin.py` shows two of the rules below: guidance in the result (`say`) and a fixed
error phrase (a name that is too long).

## Make your own

1. Copy this folder to `plugins/<name>/` (in a clone) or `<home>/plugins/<name>/`. The name is
   lower case letters, digits and `_`, starting with a letter.
2. In `plugin.toml`, change `name` to the folder name. The loader skips a plugin whose name differs
   from its folder. Folders starting with `_` are never loaded, so this one is inert.
3. Edit the four files below.
4. Turn it on in `<home>/nova.toml` (the home is `~/.nova` unless `NOVA_HOME` says otherwise):

   ```toml
   [plugins.<name>]
   enabled = true
   greeting = "Ahoy"   # any [config] key
   ```

5. Run `python -m speakrail plugin list`: on, off or skipped (with the reason), what each plugin
   contacts, and the prompt size of the declared tools. It imports the enabled plugins.

Everything is off until `enabled = true`; plugins load at server start, so restart after a change.

## Settings

The example has one setting, `greeting` (default `Hello`): the word its tool opens with. It is set
in `[plugins.<name>]` as above, or with `NOVA_PLUGIN_<NAME>_GREETING` (upper case), which wins over
the file. Change it to see the tool answer differently. Give every key you add to `[config]` a
default and a comment, because a key the manifest does not list is refused at load.

## The four files

- `plugin.toml`: the manifest. Keys: `name`, `description`, `version`, `contacts` (every outside
  host, `[]` if none), `hosted_model` (true if conversation text goes to a hosted model),
  `secrets` (the only names `ctx.secret()` returns; upper-case variable names, never a system one
  such as `PATH`, `HOME`, `LANG` or one starting `LC_`, `XDG_`, `NOVA_`, `SPEAKRAIL_`, or the plugin
  is skipped: `plugin_api.child_env` removes every plugin's secrets from the environment of a child
  process you start, so a child that needs your own secret gets it as
  `child_env(MY_KEY=ctx.secret("MY_KEY"))`), `python_requires` (import names checked at
  load, never installed), the optional `ability` (one line, in plain words, of what the plugin
  lets the assistant do, such as "read the household calendar"; it joins the prompt's ability
  line while the plugin is on, and a plugin without one is left out), the optional
  `agent_purposes` (only `["code"]`, any other value skips
  the plugin: the plugin may start code jobs on the agent; `plugin list` then says `<plugin> may
  start code jobs through the agent`, or `<plugin>: code jobs unavailable (no provider serves
  code)` when the agent has no "code" purpose), and the `[config]` table of defaults. Config
  values are flat: a string, boolean, number or a list of one of those. A user's value must have
  the type of its default; an unknown key skips the plugin.
- `plugin.py`: defines `plugin = Plugin()` and registers on it. Import only from
  `speakrail.plugin_api`, the standard library and third-party packages; never from other
  plugins or from the rest of `speakrail`.
- `README.md`: what it does, what it contacts, its settings.
- `tests/`: use `speakrail.plugin_api.testing` (`FakeContext`, `call_tool`).

## What you can register

- `@plugin.tool(name, spec, stateful=False, timeout_s=None)` on `async def fn(ctx, **arguments)`.
  `stateful=True` is only for a tool with side effects that must not happen for a reply that is
  thrown away (writing a note, switching a light): core holds it until the reply is adopted.
  Remembering things for the conversation needs no flag: use `ctx.state`, in any tool.
- `@plugin.tool(name, spec, trusted=True)`: declared only in sessions that presented the access
  key; `@plugin.tool(name, spec, setting="key")`: declared only while the plugin's boolean
  `[config]` key is true (a key that is missing or not a boolean skips the plugin with `tool
  '<name>': setting '<key>' must be a boolean in [config]`). Elsewhere the tool is not declared
  and a call of it by name is refused. A lead tool takes neither.
- `@plugin.tool(name, spec, lead=True)`: the lead tool; the first one in config order leads. It is declared first
  in the block, where core's own `web_search` is otherwise, and only in sessions that search (the
  same condition); it runs even in a session without the other tools, and only in a session
  that declares it (a call of it by name elsewhere is refused, as any undeclared tool's). It declares exactly
  `args {"query": "string"}`, or the plugin is skipped. Only a lead tool's `spec` may be a
  callable, `spec(sc: SpecContext) -> dict`: sync and quick, called once as each session builds
  its block with `sc.handoff` (the session's hand-off tool, or `None`) and `sc.assistant_name`, and
  once at load with `handoff=None` to check it. If it raises or returns a spec that is not valid,
  the tool is left out of that session, logged once. When a second plugin claims the lead, its
  tool is declared with the other plugin tools and `plugin list` says so.
- `@plugin.check` on `fn(ctx)`: return `None` when ready, else the reason shown by `plugin list`.
- `@plugin.prompt_fact` on `fn(ctx: PromptContext)`: sync, returns text or `None`; read only what
  is already cached, because it runs whenever a system prompt is built. `ctx` is the app context
  plus `resets` (how many times this conversation was wiped), `summarised` (an earlier part
  is carried as a summary), `personas` (the names of the listed personas, read when the
  session started) and `voices` (the ids of the TTS voices, as for a phrase handler). The text is one sentence or a block, stripped at its ends and otherwise as
  written; one longer than `plugin_fact_max_chars` (4000) is left out, and logged
  once per plugin for as long as the server runs (a later one is left out silently). A limit of 0 or
  less leaves every fact out.
- `@plugin.prompt_fact(lead=True)`: a lead fact, saying what the lead tool does (for example "You
  can search the web."). It is fact 1, before the user's city, and is shown only in a session
  that declares the lead tool; a session that declares no search tool says nothing of searching.
  A lead tool needs no lead fact, but without one the model's Facts do not mention search.
  Only the plugin whose lead tool leads may have one: a plugin with a lead fact and no lead tool,
  or whose lead tool another plugin holds, is skipped.
- `@plugin.on(event)`; handlers are sync or async. `conversation_reset` runs with the ended
  conversation's state, already detached from the session (new tool calls see a fresh one), so
  use it to save or announce, not to clear. It also runs when a session closes, after
  `session_end`:
  - `server_start`, `server_stop`: `fn(ctx: AppContext)`
  - `session_start`, `conversation_reset`: `fn(ctx: ToolContext)`
  - `session_end`: `fn(ctx: ToolContext, transcript: list[str])`
- `@plugin.phrase(*phrases)` on a sync `fn(ctx: PhraseContext, phrase: str) -> None`: called
  when the user says one of `phrases` (such as `"go away"`), with the phrase as you wrote it, so
  one handler can serve several. Core matches only the words the session takes as the user's:
  after the wake gate (nothing while she is asleep) and the echo filter (never her own voice),
  never a peek's early guess, each phrase once. It matches anywhere in what is said, across
  short pauses and transcript events: "I told the dog to go away" says "go away" too. Case,
  punctuation, apostrophes and hyphens do not count; a phrase is 1 to `PHRASE_MAX_WORDS` (6)
  words, registered once per plugin, or the plugin is not loaded. The words heard so far are
  forgotten when she wakes or sleeps, on a reset, and after a silence of more than 2 seconds
  between two words (`Phrases.PHRASE_GAP_S`). Handlers run on the event loop in plugin
  order, then registration order, and must return at once; one that raises is logged with your
  plugin's name. The timeline gets `(phrase: <plugin> heard '<phrase>')`. `ctx` is the app
  context plus `session_key` and `sleep_after_reply(why)`: with the wake word on and her awake,
  she sleeps once the current reply has played, as after "bye <name>" (True; the timeline says
  `(wake gate: <why>, sleeping after the reply)`); asleep, with the wake word off or a sleep
  already pending, nothing changes (False). `ctx.persona` is the persona the conversation runs
  as, and `ctx.use_persona(name)` switches to any persona the drawer lists (a built-in or a
  persona file), or with `""` back to the user's own (the `persona` setting). The conversation
  starts over as it, as a chat reset does (the user's standing instructions stay), from the
  next reply; if a reply is playing, when it ends. The timeline says `(persona -> <name>)`. The
  switch lasts for that session: a sleep keeps it, the user's settings never change, and a new
  conversation from the drawer goes back to the user's persona. `use_persona` answers False,
  and changes nothing, when the conversation already runs as it or no persona has that name.
  `ctx.personas` are the names of the listed personas. What it spawns ends with the session.
  `ctx.voices` are the ids of the TTS voices the server listed when the session started, in its
  order (a cached list, never a request; empty before the server answered and for a speech
  engine with one voice), and `ctx.use_voice(name)` picks one, or with `None` the default the
  settings give. It is the setting the drawer's voice list saves, so it lasts and the drawer
  shows it; the reply to the phrase speaks in it (a reply adopted from the first words, none of
  whose audio has played yet, is cut and made again; one whose audio began finishes in the old
  voice and the switch applies from the next reply). The timeline says `(voice -> <name>)`.
  False for an id not in `ctx.voices`, the voice already in use, or an engine with one voice.
  `PromptContext.voices` is the same list. Set `plugin.wants_voices = True` when the plugin
  reads either: core asks the server for its voices at a session start only while a loaded
  plugin has set it, and waits up to a second for the answer before the session hears you.
  In tests, `testing.FakePhraseContext` (each `sleep_after_reply` in `sleeps`, each switch in
  `personas_used`, each voice pick in `voices_used`) and `call_phrase(plugin, phrase, ctx)`.
- `@plugin.phrase_maker` on a sync `fn(ctx) -> {phrase: handler}`: phrases that depend on what
  is there, such as one per listed persona (`ctx.personas`; `ctx` is a phrase handler's).
  Core calls it once per session, when the session first hears the user, so a persona file
  added later has its phrases from the next session. Each handler is `handler(ctx, phrase)` as
  for `@plugin.phrase`, and a made phrase is matched like a registered one, after them. A
  phrase `@plugin.phrase` would refuse (or that your plugin has already) and a handler that is
  not a sync function of two arguments are left out of that session and logged; `fn` raising
  or not giving a mapping gives no phrases. `call_phrase` reaches made phrases too.
- `@plugin.reply_filter` on a sync `fn(ctx: ReplyContext) -> ReplyFilter | None`: core calls it as
  each reply's first text arrives (`ctx.voice` is the voice the reply is spoken in); the filter
  it returns gets that reply's text as it streams, `feed(text, final=False) -> Fed`. `Fed.text` is
  what the page shows and the speech engine speaks: the filter may drop text or hold it back
  until it can decide (the reply's first audio waits for it, so hold a few characters at most),
  and must release all it holds when `final` is true (the end of each stretch of text: a reply with
  tool calls has more than one). `Fed.delivery`, `Delivery(instruction, cfg_scale)`, sets how the
  whole reply is spoken (Breeze takes it; other engines ignore it), in the one result that decides
  it. `Fed.kept` is text the filter took off that the model still sees at the head of its own reply
  in its context, so it goes on writing it. The reply's first clause is then not taken from the
  phrase cache. Filters of several plugins run in config order, each on the previous one's output;
  one that raises is dropped for that reply (logged with your plugin's name) and the text goes on
  unchanged. It runs on the event loop: return at once. Test a filter by calling `feed`.
- `@plugin.fill_in` on a sync `fn(ctx) -> FillIn | None`, called once as each session starts: a
  short filler to say while the reply to the user's turn is slow to begin. `FillIn(delay_s,
  texts, pick)`: `delay_s` is how long the turn may go without reply audio before one filler is
  said; `texts` are the phrases it may say, and only those already in the current voice's phrase
  cache are spoken (core renders them with the voice's other phrases while idle; a filler not
  cached yet is skipped, never synthesized on the hot path); `pick()` chooses the next one, or
  None, sync on the event loop. Core starts the wait when the user's turn ends, cancels it and
  stops any filler when reply audio starts, and offers one when a tool call or hand-off starts
  with no audio playing, at most one filler per wait. A filler is never in the model's context,
  the transcript or the page, and barge-in stops it as it stops a reply. Several plugins may
  register one: the first in config order is used. The `thinking_sounds` plugin is the example.
- `@plugin.panel(title)` on `fn(ctx)` (sync or async) returning rows, and
  `@plugin.action(name, *, label, confirm="")` on `async fn(ctx, row_id) -> dict`: a section of
  the settings drawer with a button per row (see "Drawer panels" below).
- `@plugin.command(name, help="")` on a sync `fn(ctx: CommandContext, args: list[str]) -> int`:
  a command the user runs with `python -m speakrail plugin run <plugin> <name> [args...]`; the
  words after the name are `args`, and the return is the exit code. The name is lower case
  letters, digits and `_`, starting with a letter. `ctx` has `name`, `config`, `data_dir`,
  `home`, `log`, `assistant_name`, `core`, `secret()` and `slot()`, and no `say_later`, `spawn`, `tasks`
  or session: a command runs in its own process, not in the server. The plugin must be enabled,
  but its checks are not run, so a command runs even when its plugin's check would fail (a
  `setup` command can make ready what a check asks for). `ctx.slot()` in a command imports
  every other enabled plugin, as `plugin list` does, and their load-time checks run then; some
  contact a network host. The command's own plugin is not imported again (its module code runs
  once), so a slot it fills itself is not given. It never gives the `agent` or `frontier`
  provider. `plugin run` writes its own lines to stderr, leaving stdout to the command. It
  refuses with one line and exit 2 (`no such plugin: <plugin>`, `plugin
  <plugin> is not enabled`, `plugin <plugin> has no command <command>`, `plugin <plugin> could
  not load: <reason>`); a command that raises exits 1 with `command <command> failed
  (<ExceptionType>)`, never the exception's text, and one that returns anything but an `int` from 0
  to 255 (a `bool` or `None` too) exits 1 with `<plugin> <command>: did not return an exit code` on
  stderr. `plugin list` ends with a `<plugin> commands: ...` line for each enabled plugin that
  has commands `plugin run` can run: one that is on, or one skipped by its own check (it needs
  its `setup`). In tests, `testing.FakeCommandContext` stands in for `ctx`.
- `@plugin.provides(slot)` on `fn(ctx)`: fills a slot, called once; the slot names and method
  shapes are in `plugin_api/slots.py`, and core calls a helper or house provider through
  `plugins.call_slot` (an `agent` or `frontier` one through its task registry, below).
  The `agent` slot is the hand-off: its object has the attributes `tool`, `spec`, `fact` and
  `limit_s` (read once at load, `{name}` filled in the spec and the fact; a bad one skips the
  plugin; the spec's `args` must have `task`, the text core hands over) and the methods
  `async run(job)` (an `AgentJob` core built, whose `conversation` is the last 30 lines of what
  was said; return `{"answer": text}` or `{"error": text}`) and `forget(key)` (a plain function
  that returns at once: an `async` one skips the plugin, since core does not await it). `key` is
  a conversation's key on a chat reset, or a session's key when it ends: forget what is kept
  under `key` itself and under each `key#...`, never under a key that merely starts with it.
  Core declares the tool only in a session that presented the access key, runs `run` on its task
  registry with your `limit_s` plus a margin, and gives the model a fixed error for an exception,
  a hang or any other result. A `run` that is cancelled must end whatever it started before it
  returns (`kill_group` below).
  `FakeContext.agent_jobs(task, ...)` builds the jobs core would, for a test of `run`.
  `plugin_api.wordings` has the fixed error texts core's runners give (`COULD_NOT_START`,
  `FAILED`, `UNREADABLE`, `TIMEOUT`, `REFUSED`, `UNAVAILABLE`) and `failed()` / `run_failure()`.
  `await plugin_api.runs.start_child(argv, env=..., cwd=...)` starts such a child (pid at once,
  its pipes as asyncio streams) so that a cancel during the start ends it rather than leaving it
  running unseen; `await plugin_api.runs.kill_group(proc)` stops a child together with everything
  it started
  (SIGTERM to its process group, then SIGKILL to what is left a second later; call it however the
  run ended, since programs the child started may outlive it), but only a child started in a
  session of its own (`start_new_session=True`, so its pid leads its own process group);
  `await runs.output_read(proc, reading)` waits for the child's exit and for `reading`, the task
  reading its pipes, but not long after the exit; `write_record(log_dir, file_name, rec)`
  appends `rec` as one JSON line to `file_name` (a plain file name, no folders) directly inside
  `log_dir`, which should be a folder you own: your plugin's data folder.

Tool results must be dicts of text keys and plain values (text, finite numbers, booleans, lists,
dicts), at most 5000 values, 32 levels and 32000 characters, or a fixed error answer replaces them;
the model gets a plain copy. Only async handlers are time-limited (`plugin_event_timeout_s`), and
tools (`timeout_s`), but neither stops code that blocks the event loop; that freezes every
session's audio, so await (`aiohttp` via `ctx.http`, `asyncio.to_thread` for blocking libraries).
A tool that timed out may still be unwinding when the next call starts, so cleanup in `finally`
should not await or rely on shared state; and a tool that keeps running past its limit (by
ignoring its cancellation) blocks further calls to itself, answered as still busy, until it ends.

`ctx` gives `config` (defaults merged with the user's table), `secret(name)`, `data_dir`
(`<home>/plugin_data/<name>/`), `home` (city, timezone), `assistant_name`, `core` (a read-only `CoreView` of core's paths, built
fresh on each access: `persona_dir`, `sessions_dir` (`None` when sessions are not saved),
`tokenizer_dir`, `server_log`, `python`, `repo_root` (the checkout the server runs from) and
`parse_persona(text)`; tests get `testing.fake_core(root)`), `slot(name)` (never
the `agent` or `frontier` provider: `None` for those, as core runs them behind its gates),
`say_later(kind, result, notice="")` (a `notice` is one line shown on the page with a ring, as text,
cut to `NOTICE_MAX_CHARS`), `spawn(coro)`, `log`; tools and session handlers also get `http` (the session's client: never close it),
`utterance`, `state` (a dict for the conversation, cleared on reset, sleep and close),
`session_id` (the session's log folder name, `"session"` when it has none) and `transcript(n)`
(a copy of the last `n` history lines of the conversation as it is now, without the summary
line; after a reset it is the new, empty history, so a `conversation_reset` handler cannot read
the wiped lines (read them in `session_end`), while a sleep keeps it; `[]` for `n <= 0` and once
the session has closed, which is after the `session_end` handlers ran). `plugin_api.when.now()` is the clock for dates you show.

Tools and session handlers also get `session_key` (a stable token for the session, `live-<n>`: the
same in every context of it, across a reset and every event; `""` without a session) and
`say_now(kind, result, notice="")`, which speaks to that one session only, as `say_later` speaks
to each: it returns 1 when the session took the result, else 0 (no session, the session is
closing or has closed, or the same checks as `say_later` failed). A context a `session_start`
handler is given may be kept and used from server work (for example, to deliver what was queued
for the user) until its session closes; drop it at `session_end`, keyed by `session_key`.
`trusted` is True when the session presented the access key (the owner's page), False otherwise
and without a session.

Tools also get `turn` (the reply's turn id, the same for every call of one reply; a speculative
reply has none until it is adopted, so it reads -1 before then, and the real one in a stateful
tool or after `tasks.start_handoff`) and `tasks`, the session's hand-off. `tasks.handoff` is the hand-off's tool name, or `None` when the session
may not hand off (its page gave no access key, or no plugin fills `agent`).
`await tasks.start_handoff(task)` starts one hand-off of `task` as the model's own call would
(no context, the last 30 lines of the conversation) and returns its task id; the answer reaches
the model later, as a hand-off's does. A speculative reply waits there until it is adopted, and
a discarded one is cancelled there, so nothing starts. It raises `TaskRefused` when no hand-off
starts (no `handoff`, an empty task, a closed session, a stopping server).

A plugin whose manifest lists `agent_purposes = ["code"]` may run code jobs on the agent from a
server-lifetime context (a server handler's, a provider's, a panel's or an action's):
`await ctx.tasks.start_code_job(job)`, `job` an `AgentJob` with `purpose="code"`, a `tier` of
`AGENT_TIERS`, `limit_s` from 0 (the provider's own limit) to 3600 and `workdir` an absolute
path of a folder that exists. Core runs it on the `agent` provider directly: the model's
`task_status` and `cancel_task` never see it, the plugin keeps its own record, and cancelling
the awaiting task cancels the run. It returns the provider's `{"answer": text}` or `{"error":
text}` whole, or a
fixed error: `unsupported` (the provider does not serve code jobs; nothing ran), `failed`, `timed
out` or `returned no usable answer`. It raises `TaskRefused`, in this order: from a session's
context (`code jobs start only from the server's context`: a tool's or session handler's
`tasks` refuses), without the manifest key, `not a code job`, `bad job: tier`, `bad job:
limit_s`, `bad job: workdir`, `no agent`. An action or a handler is cut at its own time limit
(`plugin_tool_timeout_s`, `plugin_event_timeout_s`), and the job with it: start a long job with
`ctx.spawn(...)` from a `server_start` handler.

The lead tool also keeps its search for the turn, as core does for its own web search:
`ctx.found(results, failed=False, cached=False)`, each result `{"title", "snippet", "url"}` (cut to
120 and 200 characters). Core counts the search, shows the results on the page, logs
`TOOL <name>(<query>) -> <n> results` (`-1` when `failed`) and counts a hand-off the tool starts as
the search's dig. The last call counts; without one the search has no results; a call that times
out or raises is a failed search, whatever `found` said. Asking for a hand-off ends the search:
core records it then (before a speculative reply waits for its adoption), so call `found` first;
a later `found`, timeout or raise changes nothing. From any other tool `ctx.found` does nothing
(logged once).

Core keeps the turn, so the lead tool keeps nothing per turn itself: `ctx.turn_results` is a copy
of what its earlier calls in the reply's turn kept (a speculative reply's own, then the real
turn's once adopted; build a second search's answer from these and the new results), and
`ctx.tasks.turn_started` says whether it already asked for a hand-off in this turn. For any other
tool they are `[]` and `False`.

## Providing a slot

A slot is a job one plugin does for core or for other abilities. Four exist (the methods are in
`speakrail.plugin_api.slots`): `lists` (add to the shopping list or to-do list), `notify` (send a
notification to the user's phone), `home_position` (where home is, as latitude and longitude) and
`helper` (`ask(prompt, limit_s)`: a small background text job, answered with text or None; its
caller waits at most `limit_s` seconds).

```python
from speakrail.plugin_api import Plugin, SlotUnavailable

plugin = Plugin()


@plugin.provides("notify")
def notify_slot(ctx):
    class Phone:
        async def notify(self, http, text, *, title=""):
            if http is None:
                raise SlotUnavailable("no connection")  # core goes without
            return True  # a real one sends `text` under `title or ctx.assistant_name`

    return Phone()
```

The function you register runs once at start-up, and again in `plugin list`, so keep it cheap and
do no I/O in it: connect inside the methods. `ctx.spawn` is refused when no event loop runs, as
in `plugin list`; start background work in a `server_start` handler.

A provider function that returns None declines the slot this time: the plugin stays on and the
slot stays free for another plugin. An unknown slot name, or an object missing a method, skips the
plugin with the reason. A method that raises or takes longer than `plugin_slot_timeout_s` only
means core goes without the answer.

## Drawer panels

A panel is a section of the settings drawer. `plugin.py` has one (`Recently greeted`) with an
action.

```python
@plugin.panel("Timers")
async def rows(ctx: AppContext) -> list[dict]:
    return [{"id": "t1", "text": "Pasta", "detail": "in 4 min", "actions": ["cancel"]}]


@plugin.action("cancel", label="Cancel", confirm="Cancel this timer?")
async def cancel(ctx: AppContext, row_id: str) -> dict:
    return {"cancelled": row_id}
```

- A row is `id` (text), `text`, and optionally `detail` and `actions`, the names of your own
  actions; a row without `actions` has no button. A row without a text `id` or `text` is dropped,
  and so is one whose `id` is longer than 200 characters.
  At most 50 rows are shown, and `text` and `detail` are cut at 200 characters. The page writes
  them as text, never as markup.
- `[]` shows the title with "nothing"; `None` hides the section (a setting that is off).
- A panel is polled every 3 s while the drawer is open, so it must be quick. An `async` panel runs
  on the event loop: it must not block, so file or database work goes in `asyncio.to_thread`; its
  answer is read in a thread afterwards, so return fresh rows, not live state. A
  sync panel runs in a thread, so a slow one cannot stall the server, but it must not touch state
  that your plugin's loop or tool code also writes (use `async` for that). One that raises, is not
  done within `plugin_panel_timeout_s` (3 s) or returns an answer that fails the tool-result check
  (not a list of dicts, too large, not plain data) is left out of that poll and logged with your
  plugin's name; the other panels still show. A panel still running from an earlier poll (a sync
  one's thread included) is not started again. The whole answer passes the same size check as a
  tool result (32 000 characters in all) after it is cut to the first 50 valid rows (looking at no
  more than 5000 items) with `text` and `detail` cut at 200 characters, so a long list is shown
  short, not refused; only a row carrying a lot of extra data is.
- An action name is letters, digits, `_` and `-` only, since it is part of a URL.
- An action gets the id of the row and returns a dict (checked like a tool result, under
  `plugin_tool_timeout_s`). A failure or a late answer shows the user a fixed message, never your
  exception text. A row that is already gone is an answer of your own wording, such as
  `{"error": "no such timer"}`, which the page shows.
- A non-empty `confirm` is asked first, followed by the row's text. `{name}` in a title, a label
  or a confirm is replaced by the assistant's name.
- Panels come after the drawer's own sections, in the order the plugins are enabled.
- Test with `call_action(plugin, name, ctx, row_id)` and by calling the panel function.

## Background work

`ctx.spawn(coro)` runs `coro` in the background and returns the task. From a server handler or a
slot provider it ends at server stop, from a tool or session handler when that session closes;
it is cancelled then, so release what it holds in `finally`. A failure is logged with your
plugin's name and the task ends with None. `spawn` returns the task, or None when refused: after
the server stopped or the session closed, or when no event loop runs (the coroutine is closed
and the refusal logged). Pass a coroutine object (`ctx.spawn(poll())`), not the function; the
function raises TypeError.

## Finding leaks

Before your plugin sends text elsewhere (a report, a commit, a post), ask
`plugin_api.leaks.find(text)`. It returns one reason per finding, and `[]` when it finds
nothing. It looks for:

- the shapes of keys and tokens, and IPv4 addresses;
- the value of a secret whose name looks like one (`TOKEN`, `API_KEY` ...), from the environment
  or `secrets.env`;
- every value in `secrets.env`, and every URL and URL password set for a plugin;
- every host a plugin setting names, as a whole word, in any case, and in its punycode form too.

A reason says where a value came from (`contains the host of plugins.demo.0`), never the value,
so you may log it or show it. `find(diff_text, diff=True)` reads a unified diff and counts only
its added lines.

## Declaring arguments

A tool's `spec` is `{"description": "...", "args": {"<argument>": "<type>"}}`. A trailing `?` on
the argument name makes it optional. Type words:
`string`, `int`, `number`, `bool`, `date` (YYYY-MM-DD), `datetime`, `time` (HH:MM), `email`,
`phone`, `url`, `currency`, `money`, `enum:a|b|c`, `list<T>`, `object{key: T, key?: T}` and
`object` (free-form). Also accepted as plain aliases: `str`, `integer`, `float`, `double`,
`boolean`, `dict`, `array`, `list`, `any` (read as string). An unknown word reads as `string`.
`"arg_descriptions": {"<argument>": "..."}` adds a description per argument. For anything else
give a ready JSON Schema as `"parameters"`; it wins over `args`. Every declared argument must be
a parameter of the function (checked when the plugin loads).

`{name}` in the `description`, an `arg_descriptions` value or `returns` is replaced by the
assistant's name when the plugin loads (a plain replace; other braces are left alone). A literal
`{name}` in those texts is therefore always replaced: write it some other way if you mean it.

Arguments arrive as the model sent them, with no type conversion: a number may be the string
`"6"`. Convert and check what you need, and when you cannot, return a result that says what to
ask the user (the template does this for the name).

## Rules

1. Keep tool descriptions short. Every declared tool is in the prompt on every turn.
2. Put guidance in results: tell the assistant what to say or do next, instead of explaining
   it in the description.
3. Keep accepting old argument names. The model keeps emitting ones it saw earlier; names the
   spec does not declare are dropped, but a renamed argument silently loses its value.
4. Never block a turn on a one-time lookup (geocoding, a token fetch). Do it in
   `server_start` or `session_start`, cache it, and answer from the cache.
5. Return fixed, safe error phrases. Exception text can hold paths or keys and goes to
   `ctx.log`, not to the model. An exception from a tool becomes `{"error": "failed"}`; one
   raised while the plugin loads (its import, a provider, a check) is named in the skip reason
   by its type only, so log what you need to tell it apart.
6. Test with invented data: no real names, addresses, keys or recordings, and no network.
7. Refer to "the assistant" in descriptions and results, or use `{name}` in a spec text and
   `ctx.assistant_name` in code. Its
   spoken name is a setting, so never write it yourself.
8. Make results predictable. The model is small and copies what it has seen, so the same outcome
   should always look the same ([docs/DESIGN.md](../../docs/DESIGN.md) says why):
   - one fixed shape per kind of outcome: done, failed, cancelled, nothing found, unavailable;
   - the same keys in the same order every time, and no key that appears only sometimes;
   - fixed short error phrases (rule 5);
   - one format per kind of value: times, durations, ids and lists are written one way throughout;
   - copy the nearest existing shape, in this plugin or another, before inventing one;
   - say what to do next in the result, in the same place each time;
   - test the exact dict with its key order: `assert list(result.items()) == [...]`.

   For example, a tool that looks up a recipe:

   ```python
   {"recipe": "Pea soup", "minutes": 25, "say": "Read the recipe name and time."}  # done
   {"recipe": None, "minutes": None, "say": "Say no recipe was found."}  # nothing found
   {"error": "the recipe site did not answer", "say": "Say it is unavailable."}  # unavailable
   ```

   and not `{"recipe": "Pea soup", "time": "25 min"}` one time and `{"found": False}` the next.
   The template's `say_hello` follows it: a greeting then `say`, or an error then `say`, pinned
   by `test_say_hello_has_one_fixed_shape_per_outcome_in_key_order`. This does not have to be
   perfect: it is a guideline with reasons, not something the loader checks.

## Tests

Use `plugin_api.testing`: `FakeContext.for_plugin(folder, config={...})` builds a stand-in
context with the manifest's name, `[config]` defaults and allowed secrets (`FakeContext(...)`
takes every field by hand); `call_tool(plugin, name, ctx, **arguments)` runs a tool as core does,
`call_action(plugin, name, ctx, row_id)` an action; `FakeTasks(handoff="claude_code")` is a
context's `tasks` (each started task in `.started`; `handoff=None` refuses every start),
`FakeAppTasks(result=None, refuse="")` a server context's (each code job in `.started`; it
raises `TaskRefused(refuse)` when `refuse` is set, else returns `result` or
`{"answer": "done"}`; `FakeContext(tasks=...)` takes it), and
`given_to_model(result)` is what the model is given of an agent's or frontier's result. For an
agent or frontier plugin it also has the hand-off fakes: `FakeCLI` (a fake program, with `run`
for what each run does), `FakeHttp`/`FakeResponse` with `client_sessions`,
`AsyncioSpy`, `no_sockets`, and `alive`, `gone`, `group_members` and `eventually` for processes
and waits. A plugin's tests never reach into `nova_core/tests` (`scripts/import_rules.py`);
`load_plugin(folder, config={...})` loads a folder through the real validation and import path and
raises `PluginError` with the skip reason (`secrets={...}` gives a load check the secrets the
manifest lists). The loader skips `_` folders, so use a copy under a
real name, as `tests/test_template.py` does.

From the root of the clone: `PYTHONPATH=nova_core/src .venv/bin/python -m pytest plugins/<name>`.
For a plugin in `<home>/plugins/<name>`, run the clone's Python from anywhere:
`PYTHONPATH=<clone>/nova_core/src <clone>/.venv/bin/python -m pytest --import-mode=importlib
<home>/plugins/<name>`. Set `NOVA_HOME` to an empty temporary folder so a test can never touch your real home. A
context has no `data_dir` unless you pass `data_dir=tmp_path` to `FakeContext` or `load_plugin`.

## Override from the environment

`NOVA_PLUGIN_<NAME>_<KEY>` sets a key for one run, with the name and key upper-cased and `-`
turned into `_`: `NOVA_PLUGIN_HELLO_GREETING=Ahoy`, `NOVA_PLUGIN_HELLO_ENABLED=true`. A string
is taken as written; other types are read as TOML (`true`, `3`, `["a", "b"]`).

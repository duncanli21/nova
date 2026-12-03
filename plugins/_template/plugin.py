"""A minimal plugin: one tool, one load check, one event handler, one drawer panel with an action.

Import only from `speakrail.plugin_api`, the standard library and third-party packages.
"""

import itertools

from speakrail.plugin_api import AppContext, Plugin, ToolContext

plugin = Plugin()

# How many greeted names the drawer panel lists; the drawer is narrow.
RECENT_KEEP = 5
# Who was greeted lately, oldest first: row id -> name. Kept in memory only, so a restart clears it.
RECENT: dict[str, str] = {}
_row_ids = itertools.count(1)

# A spoken name is short; a longer value is a transcription slip and is not worth repeating.
MAX_NAME_CHARS = 40
# What the model is told when a tool fails or refuses. Fixed text only: exception text or the
# user's own words can hold paths or keys, and the model repeats what it is given.
NAME_TOO_LONG = {"error": "that name is too long", "say": "Ask the user for a shorter name."}

# Keep the description short: every declared tool costs prompt space on every turn. Say what the
# tool is for, not how it works. Name an argument in `args` only if the function accepts it.
SAY_HELLO = {
    "description": "Greet a person.",
    "args": {"name?": "string"},
}


@plugin.tool("say_hello", SAY_HELLO)
async def say_hello(ctx: ToolContext, name: str = "") -> dict:
    # Arguments arrive as the model sent them, unconverted (a number may even arrive as text), so
    # convert and check what you need. Arguments the spec does not declare are dropped before this
    # runs, so a model that still sends an old name does not break the call.
    name = str(name).strip()
    if len(name) > MAX_NAME_CHARS:
        return dict(NAME_TOO_LONG)
    if name:
        # ctx.state is this plugin's memory for the conversation; any tool may use it.
        ctx.state.setdefault("greeted", []).append(name)
        RECENT[str(next(_row_ids))] = name
        while len(RECENT) > RECENT_KEEP:
            del RECENT[next(iter(RECENT))]
    greeting = str(ctx.config["greeting"])
    # Results must be a dict with string keys that json.dumps accepts. Say what to do next:
    # the model follows an instruction in the result better than a rule in the description.
    return {
        "greeting": f"{greeting}, {name}!" if name else f"{greeting}!",
        "say": "Say the greeting aloud as it is.",
    }


@plugin.panel("Recently greeted")
async def recently_greeted(ctx: AppContext) -> list[dict]:
    # The drawer polls this every 3 seconds while it is open, so answer at once. This is async so
    # it runs on the event loop, beside the tool that writes RECENT; a sync panel would run in a
    # thread and must not touch what the rest of the plugin writes. Work that blocks (a file, a
    # database) goes in `asyncio.to_thread`. Return [] to show the title with "nothing", None to
    # hide the section.
    # `id` and `text` are required; `detail` and `actions` (names registered with @plugin.action)
    # are optional, and a row without `actions` has no button.
    return [
        {"id": row_id, "text": name, "actions": ["forget"]}
        for row_id, name in reversed(RECENT.items())
    ]


@plugin.action("forget", label="Forget", confirm="Forget this name?")
async def forget(ctx: AppContext, row_id: str) -> dict:
    # The page asks the confirm text, followed by the row's text, before it calls this. Say what
    # happened in a dict; a row that is already gone is an answer, not an exception.
    if RECENT.pop(row_id, None) is None:
        return {"error": "no such name"}
    return {"forgot": True}


@plugin.check
def ready(ctx) -> str | None:
    # A load check runs once when the plugin loads. The returned text is the reason `plugin list`
    # shows for a plugin that is skipped; None means ready.
    if not str(ctx.config["greeting"]).strip():
        return "greeting is empty"
    return None


@plugin.on("conversation_reset")
def report_greetings(ctx: ToolContext) -> None:
    # This runs with the ended conversation's state, already detached from the session (new tool
    # calls see a fresh one), so use it to save or announce what the conversation held; clearing
    # is pointless. It also runs when a session closes, after session_end.
    ctx.log.info("greeted %d people", len(ctx.state.get("greeted", [])))

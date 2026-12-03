"""The tool names core can declare, apart from plugins.

Kept out of session.py because that module loads the tokenizer when imported, and `plugin list`
needs these names on a machine where the models are not installed yet.
"""

from __future__ import annotations

from ..plugin_api.slots import HANDOFF_TOOL
from .tools import LOCAL_TOOLS, RESET_TOOL

FRONTIER_TOOL = "ask_frontier"
# The hand-off's task tools (handoffs.py declares them).
TASK_TOOLS = ("task_status", "cancel_task")

# The names core declares, whatever the config: a plugin may not take
# one (an agent provider may take HANDOFF_TOOL, the hand-off's trained name). A name in the trained
# catalog that core no longer declares is free for a plugin, which keeps its trained name.
CORE_TOOL_NAMES = {
    *LOCAL_TOOLS,
    RESET_TOOL,
    HANDOFF_TOOL,
    FRONTIER_TOOL,
    *TASK_TOOLS,
}

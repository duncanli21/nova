"""The one door through which core reaches the house: lists, phone push.

Each function asks the plugin that provides the slot of that name (`plugins.call_slot`). Every
function is async, never raises and answers "nobody can do this" with None or False, so a
caller needs no `try` of its own. A task being cancelled is not an error and passes through.
"""

from __future__ import annotations

import logging

from .. import plugins

log = logging.getLogger(__name__)

# What the old code allowed a request to the house, and so what a slow but successful call may take:
# the default slot limit (8 s) would cut an add that then fell back and saved the item twice.
STATES_S = 8  # reading the to-do lists
SERVICE_S = 10  # one service call: adding the item, reading the list back, a phone push
# Added to each limit: the requests are summed at their own limits, and a call cut at exactly that
# sum would lose the race against the last of them.
MARGIN_S = 2
# list_add and todo_add: read the lists, add the item, count the open items.
LISTS_TIMEOUT_S = STATES_S + 2 * SERVICE_S + MARGIN_S
NOTIFY_TIMEOUT_S = SERVICE_S + MARGIN_S


def _sendable(method: str, answer) -> dict | None:
    """What a list answer goes on to the model as: the answer checked the way a tool result is,
    since the add tools return it. One that fails the check is no answer, so the caller falls
    back; the log names the method and what is wrong, never the value."""
    if answer is None:
        return None
    checked = plugins.vet_result(answer)
    if isinstance(checked, str):
        log.warning("lists %s: the answer was dropped, it is %s", method, checked)
        return None
    return checked


async def list_add(http, list_name, item) -> dict | None:
    """the provider's answer; None when nobody keeps lists, it is unreachable or answers badly"""
    answer = await plugins.call_slot(
        "lists", "list_add", http, list_name, item, default=None, timeout_s=LISTS_TIMEOUT_S
    )
    return _sendable("list_add", answer)


async def todo_add(http, text, due, list_name) -> dict | None:
    # Values go to the provider untouched: it decides what an empty or missing one means.
    answer = await plugins.call_slot(
        "lists", "todo_add", http, text, due, list_name, default=None, timeout_s=LISTS_TIMEOUT_S
    )
    return _sendable("todo_add", answer)


async def notify(http, text: str) -> bool:
    sent = await plugins.call_slot(
        "notify", "notify", http, text, default=False, timeout_s=NOTIFY_TIMEOUT_S
    )
    return sent is True

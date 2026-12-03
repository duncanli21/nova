"""Obsidian: notes in a vault, a folder of Markdown files (make_note, add_to_note, read_note,
search_notes). Only the folders of the `allowed` setting are touched; reading and writing are
switched separately (`read_notes`, `write_notes`). Nothing is deleted, renamed or moved. No
secrets, nothing leaves the machine."""

from __future__ import annotations

import asyncio

from speakrail.plugin_api import Plugin

from . import notes
from .notes import NOTE_SPECS

plugin = Plugin()

# A tool call is cut off after this long: a local disk scan of at most MAX_SCAN_FILES notes, which
# a slow or network-mounted vault could stretch.
CALL_TIMEOUT_S = 15


@plugin.check
def vault_is_safe(ctx) -> str | None:
    # Reasons name the key only: a setting's value is never put in a message.
    config = ctx.config
    if not config["vault"]:
        return "vault is not set"
    if not notes.vault_exists(config):
        return "vault is not a folder"
    allowed = config["allowed"]
    if not allowed:
        return "allowed needs at least one folder"
    if not all(notes.inside_vault(folder) for folder in allowed):
        return "allowed must hold folders inside the vault, none hidden"
    if not all(notes.folder_is_plain(config, folder) for folder in allowed):
        return "allowed must not hold a link"
    if not any(notes.within(config["inbox"], folder) for folder in allowed):
        return "inbox must be one of the allowed folders or inside one, none hidden"
    if not notes.folder_is_plain(config, config["inbox"]):
        return "inbox must not be or pass through a link"
    return None


@plugin.tool(
    "make_note",
    NOTE_SPECS["make_note"],
    stateful=True,
    timeout_s=CALL_TIMEOUT_S,
    setting="write_notes",
)
async def make_note(ctx, title="", text=""):
    return await asyncio.to_thread(notes.make_note, ctx.config, title, text)


@plugin.tool(
    "add_to_note",
    NOTE_SPECS["add_to_note"],
    stateful=True,
    timeout_s=CALL_TIMEOUT_S,
    setting="write_notes",
)
async def add_to_note(ctx, note="", text=""):
    return await asyncio.to_thread(notes.add_to_note, ctx.config, note, text)


@plugin.tool("read_note", NOTE_SPECS["read_note"], timeout_s=CALL_TIMEOUT_S, setting="read_notes")
async def read_note(ctx, note=""):
    return await asyncio.to_thread(notes.read_note, ctx.config, note)


@plugin.tool(
    "search_notes", NOTE_SPECS["search_notes"], timeout_s=CALL_TIMEOUT_S, setting="read_notes"
)
async def search_notes(ctx, query=""):
    return await asyncio.to_thread(notes.search_notes, ctx.config, query)

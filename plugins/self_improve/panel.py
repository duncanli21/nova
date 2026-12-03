"""The drawer panel's rows: the live checkout first (or how to set it up), then one per job, newest
first, with the buttons its status allows."""

from __future__ import annotations

import os
import time

from speakrail.plugin_api import leaks

from .jobs import ACTIVE, _read, all_jobs
from .live import NOT_SET_UP, readiness

# A drawer list nobody scrolls: the recent jobs; improve_status reaches the rest.
ROWS_MAX = 8
# A row is a line or two in a narrow drawer: the start of the request says which one it is.
ISSUE_MAX = 160
# Core cuts a row's detail at this length (PANEL_TEXT_MAX); the sort reason gives way first, so
# the session id at the end still shows.
DETAIL_MAX = 200
# A ready job is installed or declined; one still waiting or working can be cancelled.
ACTIONS = {"ready": ["install", "decline"], **{s: ["cancel"] for s in ("queued", *ACTIVE)}}
# Until the server runs from the live branch nothing is installed or synced: the row says how.
SETUP_DETAIL = "run: python -m speakrail plugin run self_improve setup"
# Shown in place of a sync note the leak scanner flags: the note is the supervisor's free text.
PRIVATE_NOTE = "the last sync's note held something private"

SEP = " · "


def _detail(job: dict, now: float) -> str:
    age = f"{int((now - job.get('created', now)) // 60)} min old"
    head = SEP.join([job["id"], job["status"], age])
    tail = f"{SEP}session {job['session']}" if job.get("session") else ""
    sort = job.get("sort")
    if sort:
        start = f"{SEP}{sort['scope']} {sort['kind']}: "
        room = max(0, DETAIL_MAX - len(head) - len(start) - len(tail))
        head += start + str(sort["reason"])[:room]
    return head + tail


def _sync_note(sv) -> str:
    """the last sync's note (sync.json), "" before the first sync"""
    note = (_read(os.path.join(sv.data_dir, "sync.json"), {}) or {}).get("note", "")
    if not isinstance(note, str):
        return ""
    # the whole note is scanned, so a token the cut would halve is still found
    return PRIVATE_NOTE if leaks.find(note) else note[:DETAIL_MAX]


def _live_row(sv) -> dict:
    if readiness(sv, code=False) is NOT_SET_UP:
        return {"id": "setup", "text": "not set up", "detail": SETUP_DETAIL, "actions": []}
    return {"id": "live", "text": "live branch", "detail": _sync_note(sv), "actions": ["sync"]}


def rows(sv) -> list[dict]:
    now = time.time()
    return [_live_row(sv)] + [
        {
            "id": job["id"],
            "text": str(job.get("issue", ""))[:ISSUE_MAX],
            "detail": _detail(job, now),
            "actions": list(ACTIONS.get(job["status"], [])),
        }
        for job in all_jobs()[-ROWS_MAX:][::-1]
    ]

"""amd-port: persisted reminder scheduler. Timed to-do items are scheduled here (JSON in the
plugin's data folder, reloaded on start); at the due time it pushes to the phone (HA notify service)
and says it in live sessions. Reminders that came due while the server was down are sent once,
marked late. Runs in the server's event loop (the plugin's server_start handler spawns `run`),
independent of any session. A reminder that comes due while the server stops stays in the file: it
is removed only after it was sent."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import os
import time
import uuid

import aiohttp
from speakrail.plugin_api import when

from .client import status_of

LATE_S = 120  # fired this long after its time = "late"
MAX_TRIES = 5
RETRY_S = 60  # a push that failed is tried again after this long
MAX_SLEEP_S = 30  # the longest the loop sleeps, so a clock change is noticed within this time
MIN_SLEEP_S = 0.2  # never spin: a reminder due this soon is waited for rather than polled


class Reminders:
    def __init__(self, path, client, log):
        self.path, self.client, self.log = str(path), client, log
        self._items: list[dict] = []
        # Unreadable entries that could not be moved to a .bad file: kept in the file at every save.
        self._kept: list = []
        self._wake: asyncio.Event | None = None
        self._loaded = False

    def _load(self):
        """read the JSON; a missing file is an empty list, an unreadable one is moved to <path>.bad
        (never overwritten by the next save)"""
        self._loaded = True
        try:
            with open(self.path) as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError(f"expected a list, got {type(data).__name__}")
            self._items = self._set_aside_unreadable(data)
        except FileNotFoundError:
            self._items = []
        except (OSError, ValueError) as e:
            bad = self._bad_path()
            try:
                os.replace(self.path, bad)
            except OSError as e2:
                bad = f"(could not move it: {type(e2).__name__})"
            self.log.warning(
                "%s unreadable (%s); kept as %s, starting with no reminders",
                self.path,
                type(e).__name__,
                bad,
            )
            self._items = []

    def _bad_path(self) -> str:
        """where unreadable data goes: beside the file, never over an earlier one"""
        bad = self.path + ".bad"
        return bad + f".{int(time.time())}" if os.path.exists(bad) else bad

    def _already_set_aside(self, entries: list) -> bool:
        """whether a .bad file beside the reminders already holds exactly these entries"""
        folder, prefix = os.path.split(self.path)
        for name in os.listdir(folder):
            if name.startswith(prefix + ".bad"):
                try:
                    with open(os.path.join(folder, name)) as f:
                        if json.load(f) == entries:
                            return True
                except (OSError, ValueError):
                    continue
        return False

    def _set_aside_unreadable(self, data: list) -> list:
        """the entries of `data` the scheduler can use; the others are kept in a .bad file beside
        the reminders and counted in the log (never quoted: they may hold what the user said)"""
        good = [i for i in data if _usable(i)]
        if len(good) != len(data):
            unusable = [i for i in data if not _usable(i)]
            # Set aside once: a start that finds the same entries already in a .bad file does not
            # write another copy, so a main file that cannot be saved does not fill the folder.
            try:
                if not self._already_set_aside(unusable):
                    with open(self._bad_path(), "w") as f:
                        json.dump(unusable, f, indent=1)
                self._items = good
                self._save()
                self.log.warning(
                    "%d unreadable reminder(s) set aside in a .bad file", len(unusable)
                )
            except OSError as e:
                self._kept = unusable
                self.log.warning(
                    "%d unreadable reminder(s) left in the file: %s",
                    len(unusable),
                    type(e).__name__,
                )
        return good

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self._items + self._kept, f, indent=1)
            f.flush()
            os.fsync(f.fileno())  # the data is on disk before it replaces the old file
        os.replace(tmp, self.path)

    def add(self, text: str, due: datetime.datetime, list_entity: str = "") -> dict:
        if not self._loaded:
            self._load()
        it = {
            "id": uuid.uuid4().hex[:8],
            "text": text,
            "due": due.isoformat(),
            "list": list_entity,
            "tries": 0,
        }
        self._items.append(it)
        self._save()
        if self._wake is not None:
            self._wake.set()
        return it

    def cancel(self, text: str) -> int:
        """drop pending reminders whose text matches (case-insensitive); returns how many"""
        if not self._loaded:
            self._load()
        n = len(self._items)
        self._items[:] = [
            i for i in self._items if i["text"].strip().lower() != text.strip().lower()
        ]
        if len(self._items) != n:
            self._save()
        return n - len(self._items)

    def cancel_id(self, rid: str) -> int:  # amd-port: settings drawer
        """drop the pending reminder with this id; returns how many (0 or 1)"""
        if not self._loaded:
            self._load()
        n = len(self._items)
        self._items[:] = [i for i in self._items if i.get("id") != rid]
        if len(self._items) != n:
            self._save()
            if self._wake is not None:
                self._wake.set()
        return n - len(self._items)

    def pending(self) -> list[dict]:
        if not self._loaded:
            self._load()
        return list(self._items)

    async def _complete_in_ha(self, http, it):
        """best effort: tick the item off its HA list once the reminder fired"""
        if not it.get("list"):
            return
        try:
            await self.client.call_service(
                "todo",
                "update_item",
                {"entity_id": it["list"], "item": it["text"], "status": "completed"},
                http=http,
            )
        except Exception as e:  # noqa: BLE001
            self.log.warning(
                "could not tick off a reminder in HA: %s%s", type(e).__name__, status_of(e)
            )

    async def _fire(self, http, it, notify, say):
        """`notify(http, text) -> bool` pushes to the phone; `say(kind, result)` speaks it in live
        sessions"""
        late = time.time() - due_ts(it) > LATE_S
        ok = await notify(http, it["text"] + (" (late)" if late else ""))
        result = {"reminder": it["text"], "due": it["due"], "late": late, "pushed_to_phone": ok}
        await say("reminder", result)
        it["tries"] = it.get("tries", 0) + 1
        if ok or it["tries"] >= MAX_TRIES:
            self._items[:] = [i for i in self._items if i["id"] != it["id"]]
            self._save()
            await self._complete_in_ha(http, it)
        else:  # phone push failed: retry in a minute
            it["due"] = (
                datetime.datetime.now().astimezone() + datetime.timedelta(seconds=RETRY_S)
            ).isoformat()
            self._save()
        self.log.info("fired a reminder late=%s phone=%s", late, ok)

    async def run(self, notify, say):
        """the scheduler; reloads the JSON so a restart keeps reminders; stops when cancelled"""
        self._load()
        self._wake = asyncio.Event()
        self.log.info("scheduler started, %d pending", len(self._items))
        # ones that raised: left in the file for the next start, not retried now
        failed: set[str] = set()
        async with aiohttp.ClientSession() as http:
            while True:
                now = time.time()
                live = [i for i in self._items if i["id"] not in failed]
                for it in [i for i in live if due_ts(i) <= now]:
                    try:
                        await self._fire(http, it, notify, say)
                    except Exception as e:  # noqa: BLE001 -- one reminder must not end the loop
                        failed.add(it["id"])
                        self.log.warning(
                            "a reminder failed to fire: %s%s", type(e).__name__, status_of(e)
                        )
                nxt = min((due_ts(i) for i in self._items if i["id"] not in failed), default=None)
                wait = (
                    MAX_SLEEP_S
                    if nxt is None
                    else max(MIN_SLEEP_S, min(MAX_SLEEP_S, nxt - time.time()))
                )
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), wait)


def due_ts(it) -> float:
    """a stored time as a timestamp; one without an offset (or a date alone) is in the home zone,
    so the host's own zone changes nothing"""
    due = datetime.datetime.fromisoformat(it["due"])
    return (due if due.tzinfo else due.replace(tzinfo=when.home_tz())).timestamp()


def _usable(item) -> bool:
    """an entry the scheduler can run: an id, a text and a time it can read"""
    if not (isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]):
        return False
    if not isinstance(item.get("text"), str):
        return False
    tries = item.get("tries", 0)
    if not isinstance(tries, int) or isinstance(tries, bool):
        return False
    try:
        due_ts(item)
    except (KeyError, TypeError, ValueError):
        return False
    return True

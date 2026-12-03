"""get_calendar, a read-only tool over iCloud CalDAV (not in the training catalog).
Settings: user and calendars (display names, the only calendars ever read); secret
ICLOUD_APP_PASSWORD (app-specific password, never logged). Only PROPFIND and REPORT are sent:
nothing can be written."""

from __future__ import annotations

import base64
import datetime
import difflib
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zoneinfo

import aiohttp
from speakrail.plugin_api import Plugin

plugin = Plugin()

CAL_TOOL = "get_calendar"
CAL_TOOL_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {"date?": "string", "days?": "integer", "search?": "string", "calendar?": "string"},
    "arg_descriptions": {
        "date": "the first day: today, tomorrow, a weekday name, or YYYY-MM-DD; default today",
        "days": "how many days from that date, 1 to 31; default 1",
        "calendar": "which calendar, only if the user named one (e.g. Home); otherwise leave out",
        "search": "words to look for in event titles, e.g. dentist; "
        "searches the next 90 days if no date",
    },
    "returns": "{range, events: [{calendar, title, when, location}]} or {ask, options}",
    "description": "Read the user's calendar (read-only): events on a day or over a few days, "
    "or the next events matching some "
    "words. Use it for 'what's on tomorrow', 'am I free Saturday', "
    "'when is my next dentist appointment'. "
    "If it returns ask, ask that and call again with calendar.",
}
CACHE_S = 600
# A first call makes three PROPFINDs and one REPORT per calendar, so the whole call needs more than
# the default tool limit; one request gets less, so a stuck one cannot use the whole budget.
CALL_TIMEOUT_S = 20.0
REQUEST_TIMEOUT_S = 8.0
ALL = "*"  # pick sentinel: every readable calendar
_ALL_WORDS = {"both", "all", "either", "every", "each", "everything"}
_FILLER = {"the", "one", "calendar", "my", "our", "a", "on", "in", "of"}
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
ROOT = "https://caldav.icloud.com/"


class CalendarError(Exception):
    """a failure whose message is fixed text, safe to tell the model"""


def _unfold(text):
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def _parse_dt(line, tz):
    """'DTSTART;TZID=Europe/London:20261122T150000' -> (aware datetime, all_day)"""
    head, _, val = line.partition(":")
    val = val.strip()
    if "VALUE=DATE" in head and "VALUE=DATE-TIME" not in head or re.fullmatch(r"\d{8}", val):
        d = datetime.datetime.strptime(val[:8], "%Y%m%d")
        return d.replace(tzinfo=tz), True
    m = re.search(r"TZID=([^;:]+)", head)
    if val.endswith("Z"):
        return datetime.datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=datetime.UTC
        ).astimezone(tz), False
    src = tz
    if m:
        try:
            src = zoneinfo.ZoneInfo(m.group(1).strip('"'))
        except Exception:
            src = tz
    return datetime.datetime.strptime(val[:15], "%Y%m%dT%H%M%S").replace(tzinfo=src).astimezone(
        tz
    ), False


def _unesc(s):
    return (
        s.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip()
    )


def parse_events(ics, tz):
    out, ev = [], None
    for line in _unfold(ics):
        if line == "BEGIN:VEVENT":
            ev = {}
        elif line == "END:VEVENT" and ev is not None:
            if "start" in ev:
                out.append(ev)
            ev = None
        elif ev is not None:
            key = line.split(":", 1)[0].split(";", 1)[0].upper()
            if key == "SUMMARY":
                ev["title"] = _unesc(line.split(":", 1)[1])
            elif key == "LOCATION":
                ev["location"] = _unesc(line.split(":", 1)[1])
            elif key == "DTSTART":
                ev["start"], ev["all_day"] = _parse_dt(line, tz)
            elif key == "DTEND":
                ev["end"], _ = _parse_dt(line, tz)
            elif key == "STATUS" and "CANCELLED" in line.upper():
                ev["cancelled"] = True
    return [e for e in out if not e.get("cancelled")]


def _first_day(date, now):
    s = str(date or "today").strip().lower()
    if s in ("", "today", "now", "tonight"):
        return now.date()
    if s == "tomorrow":
        return now.date() + datetime.timedelta(days=1)
    if s == "yesterday":
        return now.date() - datetime.timedelta(days=1)
    days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    for i, d in enumerate(days):
        if d in s:
            ahead = (i - now.weekday()) % 7
            if "next" in s and ahead == 0:
                ahead = 7
            return now.date() + datetime.timedelta(days=ahead)
    return datetime.date.fromisoformat(s[:10])


def _say_time(dt):
    return dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


_ORD = {
    "first": 0,
    "1st": 0,
    "former": 0,
    "second": 1,
    "2nd": 1,
    "third": 2,
    "3rd": 2,
    "fourth": 3,
    "4th": 3,
    "last": -1,
    "latter": -1,
}


def _ordinal(t: str, n: int):
    """index of 'the first one' / 'second' / 'the last one' among n options, or None"""
    hits = {_ORD[w] for w in t.split() if w in _ORD}
    if len(hits) != 1:
        return None
    i = hits.pop()
    return (i if i >= 0 else n + i) if -n <= i < n else None


def _vowels(w: str) -> str:
    return re.sub(r"[aeiouy]+", "a", w).replace(
        "m", "n"
    )  # vowel runs and the m/n nasals sound alike to ASR


def _score(a: str, b: str) -> float:
    """similarity of two spoken words: plain ratio, or (stricter: it must be >= 0.8) with vowel runs
    collapsed, since ASR swaps vowels
    (Sam -> Some, Sum)"""
    plain = difflib.SequenceMatcher(None, a, b).ratio()
    v = difflib.SequenceMatcher(None, _vowels(a), _vowels(b)).ratio()
    return max(plain, v if v >= 0.8 else 0.0)


def _fuzzy(t: str, names, floor=0.6):
    """the one calendar whose name (or one of its distinctive words) sounds like what was said;
    None if none or a tie"""
    words = [w for w in t.split() if w not in _FILLER]
    if not words:
        return None
    sc = []
    for n in names:
        parts = [w for w in re.sub(r"[^\w ]", " ", n.lower()).split() if w not in _FILLER] or [
            n.lower()
        ]
        sc.append(max(_score(w, p) for w in words for p in parts + [" ".join(parts)]))
    order = sorted(range(len(names)), key=lambda i: -sc[i])
    if sc[order[0]] < floor:
        return None
    if len(order) > 1 and sc[order[1]] >= sc[order[0]] - 0.05:
        return None
    return names[order[0]]


class Calendar:
    def __init__(self, user, pw, names, tz):
        self.user, self.pw, self.names, self.tz = user, pw, names, tz
        self.cals: list[tuple[str, str]] | None = (
            None  # (display name, url), allowlisted and readable
        )
        self.cals_at = 0.0

    def _hdr(self, depth):
        auth = base64.b64encode(f"{self.user}:{self.pw}".encode()).decode()
        return {
            "Authorization": "Basic " + auth,
            "Depth": depth,
            "Content-Type": "application/xml; charset=utf-8",
        }

    async def _req(self, http, method, url, body, depth="0"):
        async with http.request(
            method,
            url,
            data=body.encode(),
            headers=self._hdr(depth),
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S),
        ) as r:
            if r.status in (401, 403):
                raise CalendarError("calendar login refused (app-specific password revoked?)")
            if r.status >= 400:
                raise CalendarError(f"calendar server error {r.status}")
            return str(r.url), ET.fromstring(await r.read())

    async def _list_account(self, http):
        """every calendar the account can read: {lower display name: (display name, url)}"""
        base, x = await self._req(
            http,
            "PROPFIND",
            ROOT,
            '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>',
        )
        u = urllib.parse.urljoin(base, x.find(".//d:current-user-principal/d:href", NS).text)
        _, x = await self._req(
            http,
            "PROPFIND",
            u,
            '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            "<d:prop><c:calendar-home-set/></d:prop></d:propfind>",
        )
        home = urllib.parse.urljoin(u, x.find(".//c:calendar-home-set/d:href", NS).text)
        _, x = await self._req(
            http,
            "PROPFIND",
            home,
            '<d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/>'
            "</d:prop></d:propfind>",
            "1",
        )
        found = {}
        for r in x.findall("d:response", NS):
            if r.find(".//d:resourcetype/c:calendar", NS) is None:
                continue
            found[(r.findtext(".//d:displayname", "", NS) or "").strip().lower()] = (
                r.findtext(".//d:displayname", "", NS).strip(),
                urllib.parse.urljoin(home, r.findtext("d:href", "", NS)),
            )
        return found

    async def readable(self, http) -> list[tuple[str, str]]:
        """(name, url) of allowlist ∩ account calendars, in allowlist order; the account listing is
        cached 10 minutes"""
        now = time.monotonic()
        if self.cals is None or now - self.cals_at > CACHE_S:
            found = await self._list_account(http)
            self.cals = [found[n.lower()] for n in self.names if n.lower() in found]
            self.cals_at = now
        return self.cals

    async def _report(self, http, url, start, end):
        s, e = (d.astimezone(datetime.UTC).strftime("%Y%m%dT%H%M%SZ") for d in (start, end))
        body = (
            '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            "<d:prop><c:calendar-data>"
            f'<c:expand start="{s}" end="{e}"/></c:calendar-data></d:prop><c:filter>'
            '<c:comp-filter name="VCALENDAR">'
            f'<c:comp-filter name="VEVENT"><c:time-range start="{s}" end="{e}"/>'
            "</c:comp-filter></c:comp-filter>"
            "</c:filter></c:calendar-query>"
        )
        _, x = await self._req(http, "REPORT", url, body, "1")
        return [
            ev
            for cd in x.iter("{urn:ietf:params:xml:ns:caldav}calendar-data")
            for ev in parse_events(cd.text or "", self.tz)
        ]

    async def events(self, http, start, end, only=None):
        out = []
        for name, url in await self.readable(http):
            if only is not None and name != only:
                continue
            for ev in await self._report(http, url, start, end):
                ev["calendar"] = name
                out.append(ev)
        return sorted(out, key=lambda v: v["start"])

    @staticmethod
    def match(text, names):
        """the readable calendar a spoken name means ('home', 'the home one'), or ALL for
        'both'/'all of them': exact, then name inside the words, then words inside the name"""
        t = re.sub(r"[^\w ]", " ", str(text or "").lower()).strip()
        if not t:
            return None
        for test in (
            lambda n: n.lower() == t,
            lambda n: n.lower() in t,
            lambda n: any(w in n.lower().split() for w in t.split() if w not in _FILLER),
        ):
            hits = [n for n in names if test(n)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None  # two calendars fit the words: not a pick
        o = _ordinal(t, len(names))
        if o is not None:
            return names[o]
        if not (_ALL_WORDS & set(t.split())):
            f = _fuzzy(t, names)
            if f:
                return f
        return ALL if len(t.split()) <= 4 and _ALL_WORDS & set(t.split()) else None

    async def call(self, http, date="", days=1, search="", pick=None):
        """pick = the chosen calendar's name, or None for all readable ones"""
        now = datetime.datetime.now(self.tz)
        try:
            first = _first_day(date, now)
        except ValueError:
            return {"error": f"could not read the date {date!r}"}
        n = max(1, min(31, int(days or 1)))
        if search and not date:
            n = 90
        start = datetime.datetime.combine(first, datetime.time(), self.tz)
        end = start + datetime.timedelta(days=n)
        evs = await self.events(http, start, end, pick)
        if search:
            words = [w for w in re.findall(r"\w+", str(search).lower()) if len(w) > 2]
            evs = [
                e
                for e in evs
                if any(
                    w in (e.get("title", "") + " " + e.get("location", "")).lower() for w in words
                )
            ][:5]
        out = []
        for e in evs[:25]:
            d = e["start"].strftime("%A %B ") + str(e["start"].day)
            when = d + (
                ", all day"
                if e["all_day"]
                else ", "
                + _say_time(e["start"])
                + (
                    " to " + _say_time(e["end"])
                    if e.get("end") and e["end"].date() == e["start"].date()
                    else ""
                )
            )
            out.append(
                {
                    "calendar": e["calendar"],
                    "title": e.get("title", "(no title)"),
                    "when": when,
                    **({"location": e["location"]} if e.get("location") else {}),
                }
            )
        rng = first.strftime("%A %B ") + str(first.day) + ("" if n == 1 else f", {n} days")
        return (
            {"range": rng, "events": out}
            if out
            else {"range": rng, "events": [], "note": "nothing on the calendar"}
        )


# One client per configuration, so the account listing it caches outlives a conversation.
_CLIENTS: dict[tuple, Calendar] = {}


def _client(ctx) -> Calendar:
    names = tuple(n.strip() for n in ctx.config["calendars"] if n.strip())
    user, pw, zone = ctx.config["user"], ctx.secret("ICLOUD_APP_PASSWORD"), ctx.home.timezone
    key = (user, pw, names, zone)
    if key not in _CLIENTS:
        _CLIENTS[key] = Calendar(user, pw, list(names), zoneinfo.ZoneInfo(zone))
    return _CLIENTS[key]


@plugin.check
def configured(ctx) -> str | None:
    if not ctx.config["user"]:
        return "user is not set"
    if not ctx.config["calendars"]:
        return "calendars is empty"
    if not ctx.secret("ICLOUD_APP_PASSWORD"):
        return "ICLOUD_APP_PASSWORD is not set"
    return None


def ask_which(options: list[str]) -> dict:
    """the one question: names the calendars, never a person"""
    what = (
        options[0]
        if len(options) == 1
        else " or ".join(options)
        if len(options) == 2
        else ", ".join(options[:-1]) + ", or " + options[-1]
    )
    return {"ask": f"Which calendar should I check: {what}?", "options": list(options)}


@plugin.tool(CAL_TOOL, CAL_TOOL_SPEC, timeout_s=CALL_TIMEOUT_S)
async def get_calendar(ctx, date="", days=1, search="", calendar=""):
    try:
        days = int(days or 1)
    except (TypeError, ValueError, OverflowError):  # OverflowError: an infinite float
        return {"error": "days must be a whole number", "say": "Ask the user how many days."}
    cal = _client(ctx)
    try:
        return await _get_calendar(ctx, cal, date, days, search, calendar)
    except CalendarError as e:
        return {"error": str(e)}


async def _get_calendar(ctx, cal, date, days, search, calendar):
    state = ctx.state  # the pick and the miss count last for the conversation
    names = [n for n, _ in await cal.readable(ctx.http)]
    if not names:
        return {"error": "none of the allowed calendars were found"}
    if calendar:
        hit = Calendar.match(calendar, names)
        if hit is None and len(names) > 1:
            state["misses"] = state.get("misses", 0) + 1
            if state["misses"] < 2:
                return ask_which(names)
            state["pick"] = ALL  # a second miss: read everything rather than ask a third time
        elif hit is not None and len(names) > 1:
            state["pick"] = hit
            state["misses"] = 0
    pick = state.get("pick") if state.get("pick") in names or state.get("pick") == ALL else None
    if (
        len(names) > 1 and pick is None and not (search and not calendar)
    ):  # a search for a named event covers every calendar
        return ask_which(names)
    if pick == ALL or (search and not calendar):
        pick = None  # searches ignore the pick
    return await cal.call(ctx.http, date, days, search, pick)

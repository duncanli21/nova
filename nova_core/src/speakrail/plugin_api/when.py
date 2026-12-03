"""Core's spoken-date helpers, so every plugin reads "tomorrow at five" the same way.

Thin wrappers: the work is core's. Each imports core when called, so importing this module
costs nothing and `speakrail.plugin_api` still imports no core code at load.
"""

from __future__ import annotations

import datetime
import zoneinfo


def parse_due(
    text: str, now: datetime.datetime | None = None
) -> tuple[datetime.datetime | None, bool, str | None]:
    """Read a due phrase ('next tuesday', 'tonight at 8', 'in 20 minutes') in the home timezone.

    Returns `(aware datetime or None, has_time, error)`; `error` is `"unparsed"` when the text
    is not a date and `"past"` when a named day with a time is already over. `now` overrides
    the clock, for tests.
    """
    from speakrail.harness import when

    return when.parse_due(text, now)


def names_a_day(text: str) -> bool:
    """Whether lower-case `text` names a day ('tomorrow', 'friday', '12/24', 'next week') the way
    parse_due tells a time on a named day from a bare one that rolls to the next."""
    from speakrail.harness import when

    return bool(when._DAY_RE.search(text))


def say_due(dt: datetime.datetime, has_time: bool) -> str:
    """The date as it is spoken ('Tuesday November 24 at 5 PM'); the time only if `has_time`."""
    from speakrail.harness import when

    return when.say_due(dt, has_time)


def say_due_str(text: str) -> str:
    """`say_due` for an ISO date or datetime string; any other text is returned as it is."""
    from speakrail.harness import when

    return when.say_due_str(text)


def now() -> datetime.datetime:
    """The current time in the home timezone: the clock for any date a plugin shows."""
    from speakrail.harness import when

    return when.now()


def home_tz() -> zoneinfo.ZoneInfo:
    """The home time zone: what a stored time without an offset means."""
    from speakrail.harness import when

    return when.home_tz()

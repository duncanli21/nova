"""when.py: the home timezone and the spoken-date parser."""
import datetime
import zoneinfo

from speakrail.harness import when

TZ = when.home_tz()


def at(y, mo, d, h=12, mi=0): return datetime.datetime(y, mo, d, h, mi, tzinfo=TZ)


NOW = at(2026, 11, 21, 12, 0)          # a Saturday


def test_normalize_phrases():
    assert when.normalize_due("Tonight at 8") == "today at 8:00 pm"
    assert when.normalize_due("next tuesday") == "tuesday"
    assert when.normalize_due("tomorrow morning") == "tomorrow at 9:00 am"
    assert when.normalize_due("at 3") == "at 3:00 pm"            # bare small hours are afternoon
    assert when.normalize_due("at 9") == "at 9:00 am"
    assert when.normalize_due("at noon") == "at 12:00 pm"


def test_parse_tonight_and_relative():
    d, has_time, err = when.parse_due("tonight at 8", NOW)
    assert err is None and has_time and (d.hour, d.day) == (20, 21)
    d, has_time, err = when.parse_due("in 20 minutes", NOW)
    assert err is None and has_time and abs((d - NOW).total_seconds() - 1200) < 90


def test_parse_date_only_has_no_time():
    d, has_time, err = when.parse_due("tomorrow", NOW)
    assert err is None and not has_time and d.day == 22


def test_bare_clock_time_in_the_past_rolls_to_tomorrow():
    d, has_time, err = when.parse_due("at 9", NOW)               # 9 am already passed today
    assert err is None and has_time and d.day == 22 and d.hour == 9


def test_past_with_explicit_day_is_flagged():
    _, _, err = when.parse_due("today at 8 am", NOW)
    assert err == "past"


def test_garbage_is_unparsed():
    assert when.parse_due("flurble", NOW)[2] == "unparsed"


def test_say_due():
    assert when.say_due(at(2026, 11, 22, 15, 0), True) == "Sunday November 22 at 3 PM"
    assert when.say_due(at(2026, 11, 22, 15, 30), True) == "Sunday November 22 at 3:30 PM"
    assert when.say_due(at(2026, 11, 22), False) == "Sunday November 22"
    assert when.say_due_str("2026-11-22T15:00:00") == "Sunday November 22 at 3 PM"
    assert when.say_due_str("not a date") == "not a date"


def test_home_tz_is_the_config_one():
    from speakrail.config import CFG
    assert when.home_tz() == zoneinfo.ZoneInfo(CFG.home_timezone) and when.home_tz_name() == CFG.home_timezone

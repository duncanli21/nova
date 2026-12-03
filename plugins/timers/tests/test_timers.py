"""The timers as the old core module's tests had them (moved from
nova_core/tests/test_reminders_timers.py, names and assertions kept). Offline: the phone push is
faked."""

import asyncio


# ---- timers
def test_set_list_cancel_timer(timers):
    async def go():
        AT = timers().AT
        r = AT.set_timer(minutes=10, label="pasta timer")
        assert r["set"] and r["label"] == "pasta" and r["seconds"] == 600
        assert "already running" in AT.set_timer(minutes=1, label="pasta")["error"]
        t = AT.list_timers()
        assert t["timers"][0]["label"] == "pasta" and t["timers"][0]["remaining_s"] in (599, 600)
        assert "no tea timer" in AT.list_timers("tea")["error"]
        assert AT.cancel_timer("past")["cancelled"] == ["pasta"]  # substring match
        assert AT.cancel_timer()["error"] == "no timers running"

    asyncio.run(go())


def test_timer_bounds_and_bad_input(timers):
    async def go():
        AT = timers().AT
        assert "between" in AT.set_timer(seconds=0)["error"]
        assert "between" in AT.set_timer(minutes=24 * 60 + 1)["error"]
        assert "numbers" in AT.set_timer(minutes="abc")["error"]

    asyncio.run(go())


def test_cancel_ambiguity_asks(timers):
    async def go():
        AT = timers().AT
        AT.set_timer(minutes=5, label="tea green")
        AT.set_timer(minutes=5, label="tea black")
        assert "ask which" in AT.cancel_timer()["error"]
        assert "several" in AT.cancel_timer("tea")["error"]
        assert AT.cancel_timer("tea black")["cancelled"] == ["tea black"]

    asyncio.run(go())


def test_timer_expiry_goes_to_sessions_else_phone(timers, notify):
    got, sessions = [], []
    phone = notify()
    pushed = phone.texts  # what the phone was sent

    async def say_later(kind, res, *, notice=""):
        """the live sessions: each subscribed one takes the result"""
        for take in sessions:
            take(kind, res)
        return len(sessions)

    async def go():
        T = timers(slots={"notify": phone})
        T.app.say_later = say_later
        AT = T.AT
        AT.set_timer(seconds=5, label="a")
        tid = next(iter(AT._timers))
        await AT._expire(tid)  # nobody subscribed: phone push
        assert pushed == ["Your a timer is done"]
        sessions.append(lambda kind, res: got.append((kind, res["timer"])))
        AT.set_timer(seconds=5, label="b")
        await AT._expire(next(iter(AT._timers)))
        assert got == [("timer", "b")] and len(pushed) == 1

    asyncio.run(go())


def test_fmt(timers):
    AT = timers().AT
    assert (
        AT._fmt(3725) == "1 hour 2 minutes"
        and AT._fmt(61) == "1 minute 1 second"
        and AT._fmt(0) == "0 seconds"
    )


def test_a_timer_with_nobody_to_push_to_does_not_raise_and_says_so_once(timers, capsys):
    async def go():
        AT = timers().AT
        AT.set_timer(seconds=5, label="a")
        await AT._expire(next(iter(AT._timers)))

    asyncio.run(go())
    assert capsys.readouterr().out.count("[timers] fired 'a' sessions=0 phone=False") == 1

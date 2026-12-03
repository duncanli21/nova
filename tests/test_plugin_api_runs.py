"""`plugin_api.runs.kill_group`: which process group it signals, and when it leaves one alone.
The runners' own tests (plugins/hermes, plugins/claude_code) end real children; here the system
calls are stand-ins, so the cases a real child cannot stage (a reused number) are shown too."""

import asyncio
import signal
from types import SimpleNamespace

import pytest
from speakrail.plugin_api import runs

LEADER = 41_000


class Calls:
    """os.kill and os.killpg as `runs` sees them: `alive` pids answer os.kill, `members` is how
    many processes are left in the group for each later signal (0: the group is gone)"""

    def __init__(self, monkeypatch, *, alive=(), members=()):
        self.signals, self.alive, self.members = [], set(alive), list(members)
        monkeypatch.setattr(runs.os, "kill", self.kill)
        monkeypatch.setattr(runs.os, "killpg", self.killpg)

    def kill(self, pid, sig):
        if pid not in self.alive:
            raise ProcessLookupError

    def killpg(self, pgid, sig):
        left = self.members.pop(0) if self.members else 0
        if not left:
            raise ProcessLookupError
        self.signals.append((pgid, sig))


def ended(proc, wait_s=0.2):
    asyncio.run(runs.kill_group(proc, wait_s))


def test_nothing_started_is_left_alone(monkeypatch):
    calls = Calls(monkeypatch, members=[1])
    ended(None)
    assert calls.signals == []


def test_a_running_leader_gets_sigterm_and_nothing_more_once_its_group_is_gone(monkeypatch):
    calls = Calls(monkeypatch, alive={LEADER}, members=[2, 0])
    ended(SimpleNamespace(pid=LEADER, returncode=None))
    assert calls.signals == [(LEADER, signal.SIGTERM)]


def test_members_left_after_the_leader_exited_get_sigterm_then_sigkill(monkeypatch):
    """the leader's exit does not end its group: what is left past the wait gets SIGKILL"""
    calls = Calls(monkeypatch, members=[1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    ended(SimpleNamespace(pid=LEADER, returncode=0), wait_s=0.2)
    assert calls.signals[0] == (LEADER, signal.SIGTERM)
    assert calls.signals[-1] == (LEADER, signal.SIGKILL)
    assert {sig for _, sig in calls.signals[1:-1]} <= {0}


def test_a_group_whose_number_another_process_holds_again_is_left_alone(monkeypatch):
    """once the leader was reaped its number is free: a live process under it is someone else's,
    and so is any group of that number"""
    calls = Calls(monkeypatch, alive={LEADER}, members=[1, 1, 1])
    ended(SimpleNamespace(pid=LEADER, returncode=0))
    assert calls.signals == []


def test_a_reaped_leaders_number_held_by_a_process_not_ours_to_signal_is_left_alone(monkeypatch):
    """os.kill answers EPERM: a live process of another user holds the number, so the group of
    that number is someone else's"""
    calls = Calls(monkeypatch, members=[1, 1, 1])

    def kill(pid, sig):
        raise PermissionError

    monkeypatch.setattr(runs.os, "kill", kill)
    ended(SimpleNamespace(pid=LEADER, returncode=0))
    assert calls.signals == []


def test_a_group_not_ours_to_signal_gets_nothing_more(monkeypatch):
    """os.killpg answers EPERM (the group is no longer one we may signal): no wait, no SIGKILL"""
    calls = Calls(monkeypatch, alive={LEADER})

    def killpg(pgid, sig):
        calls.signals.append((pgid, sig))
        raise PermissionError

    monkeypatch.setattr(runs.os, "killpg", killpg)
    ended(SimpleNamespace(pid=LEADER, returncode=None))
    assert calls.signals == [(LEADER, signal.SIGTERM)]


@pytest.mark.parametrize("returncode", [None, 0])
def test_a_group_already_gone_gets_nothing(monkeypatch, returncode):
    calls = Calls(monkeypatch, alive={LEADER} if returncode is None else set(), members=[0])
    ended(SimpleNamespace(pid=LEADER, returncode=returncode))
    assert calls.signals == []

"""What every hand-off and question runner shares because it carries a safety or privacy rule:
starting a child so that a cancel cannot leave it running unseen, reading its output without
waiting on what it left behind, ending its run together with everything it started, and writing
one run's log record."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import time
from collections.abc import Sequence

# How long a group is given to end after SIGTERM before whatever is left of it gets SIGKILL.
REAP_S = 1.0
# How long a child's pipes are still read after it exited: what it wrote is in them by then, so
# this bounds only a program it left behind that holds them open. Seconds, for a loaded machine.
DRAIN_S = 1.0
# How often a child's exit, and its group's end, are looked for.
POLL_S = 0.05


def _signal_group(proc, sig: int) -> bool:
    """`sig` to the process group `proc` leads, when that group is still the child's: whether a
    process got it (signal 0 asks only whether one is left).

    A leader that has been reaped (its `returncode` known) cannot be given to another process
    until its group is empty, since the number is the group's id while a member lives; when a
    live process does hold it, the group is someone else's and it is left alone. What remains is
    a number that went to another process which also ended again, all between the leader's exit
    and this call: that needs Linux to hand out every other pid first (it counts up to pid_max
    before it reuses one).
    """
    if proc.returncode is not None:
        try:
            os.kill(proc.pid, 0)
        except ProcessLookupError:
            pass
        except OSError:  # there, but not ours to signal: someone else's
            return False
        else:
            return False
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        return False
    return True


async def kill_group(proc, wait_s: float = REAP_S) -> None:
    """End the run of `proc` (a child started in a session of its own, so its pid leads its own
    process group) with everything it started: SIGTERM to the whole group, whether or not the child
    itself has already exited, then, after up to `wait_s`, SIGKILL to whatever is left. Returns at
    once when nothing is left; None (nothing started yet) and a group that is gone or no longer
    the child's are left alone. A cancel during the wait still sends the SIGKILL."""
    if proc is None or not _signal_group(proc, signal.SIGTERM):
        return
    deadline = time.monotonic() + wait_s
    try:
        while time.monotonic() < deadline and _signal_group(proc, 0):
            await asyncio.sleep(POLL_S)
    finally:
        _signal_group(proc, signal.SIGKILL)


class Child:
    """The child `start_child` started, in a session of its own: what a runner asks of one.

    Its pid is known from the moment the program was started, before any of it is awaited, which
    is what lets a cancel still end its whole group while its pipes are being connected."""

    def __init__(self, popen: subprocess.Popen) -> None:
        self._popen = popen
        self._pipes: list = []  # the asyncio transports of the pipes: ours to close
        self.stdin: asyncio.StreamWriter | None = None
        self.stdout: asyncio.StreamReader | None = None
        self.stderr: asyncio.StreamReader | None = None

    @property
    def pid(self) -> int:
        return self._popen.pid

    @property
    def returncode(self) -> int | None:
        """None while it runs; the exit status once it has ended, which reaps it (as asyncio's
        own process does when the child watcher notices the exit)"""
        return self._popen.poll()

    async def wait(self) -> int | None:
        while (code := self.returncode) is None:
            await asyncio.sleep(POLL_S)
        return code

    def close(self) -> None:
        """Let go of our ends of its pipes: a program it left behind may hold the child's ends"""
        for transport in self._pipes:
            transport.close()
        self._pipes.clear()
        for pipe in (self._popen.stdin, self._popen.stdout, self._popen.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()


async def _connect(child: Child, popen: subprocess.Popen) -> None:
    """`popen`'s pipes as asyncio streams, one at a time so a cancel leaves only ours to close"""
    loop = asyncio.get_running_loop()
    if popen.stdin is not None:
        transport, protocol = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, popen.stdin
        )
        child._pipes.append(transport)
        child.stdin = asyncio.StreamWriter(transport, protocol, None, loop)
    if popen.stdout is not None:
        reader = asyncio.StreamReader()
        transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), popen.stdout
        )
        child._pipes.append(transport)
        child.stdout = reader
    if popen.stderr is not None:
        reader = asyncio.StreamReader()
        transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), popen.stderr
        )
        child._pipes.append(transport)
        child.stderr = reader


async def start_child(
    argv: Sequence[str],
    *,
    env: dict,
    cwd: str | None = None,
    stdin: int = subprocess.PIPE,
    stdout: int = subprocess.PIPE,
    stderr: int = subprocess.PIPE,
) -> Child:
    """Start `argv` with `env` in a session of its own, so its pid leads its own process group.

    A cancel that lands while it is still starting (its pipes are not connected yet) ends its
    whole group before it goes on: the caller never got the child, so by then it could not have
    stopped what the child had already started. asyncio's own `create_subprocess_exec` cannot:
    it gives up the child only after its pipes are connected, and a cancel there ends just the
    child itself, leaving what it started behind. A program that cannot be started raises
    OSError, as that does."""
    popen = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        bufsize=0,
        start_new_session=True,
    )
    child = Child(popen)
    try:
        await _connect(child, popen)
    except BaseException:
        await kill_group(child)
        child.close()
        raise
    return child


async def _exited(proc) -> None:
    # asyncio's wait() also waits for the pipes to close, which a leftover may hold; polled, so
    # an exit is seen up to POLL_S late
    while proc.returncode is None:
        await asyncio.sleep(POLL_S)


async def output_read(proc, reading: asyncio.Future, drain_s: float = DRAIN_S) -> None:
    """Wait until the child `proc` has exited and `reading` (what reads its pipes to their end) is
    done, but give `reading` only `drain_s` after the exit: a program the child left behind may
    hold the pipes open long after the answer. An error `reading` raised is raised here; when it
    is not done, the caller stops it and keeps what it read."""
    exited = asyncio.ensure_future(_exited(proc))
    try:
        await asyncio.wait({reading, exited}, return_when=asyncio.FIRST_COMPLETED)
        if reading.done():
            reading.result()
            await exited
        else:
            await asyncio.wait({reading}, timeout=drain_s)
            if reading.done():
                reading.result()
    finally:
        exited.cancel()


def write_record(log_dir: str | None, file_name: str, rec: dict) -> None:
    """append `rec` as one JSON line to `file_name` in the folder `log_dir`; nothing
    without a folder, and a disk that refuses it does not stop the conversation. `file_name` is
    a plain name, joined to `log_dir` as given: `log_dir` should be a folder the caller owns"""
    if not log_dir:
        return
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, file_name), "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass

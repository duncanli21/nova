"""Starts Hermes Agent (`hermes chat`) as a child process and reads what it says.

General on purpose: toolsets, turn limit, model, provider, the query file and extra arguments are
parameters, so the shape of one job (the helper's single turn) is its caller's choice.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from typing import NamedTuple

from speakrail.plugin_api.runs import REAP_S, kill_group, output_read, start_child
from speakrail.plugin_api.wordings import TIMEOUT, UNREADABLE, run_failure

from .sessions import (
    Profile,
    SessionWatch,
    hidden_instead,
    session_watch,
    title_taken,
    without_session_lines,
)

# Hermes' own session, UI and RPC variables must not reach a child Hermes: it would think it is
# the parent's tool call.
ENV_DROP = (
    "HERMES_SESSION_",
    "HERMES_UI_",
    "HERMES_RPC_",
    "HERMES_CRON_",
    "HERMES_KERNEL",
    "HERMES_DELEGATED",
    "_HERMES_",
)
ENV_DROP_KEYS = ("AI_AGENT", "HERMES_AGENT")
# Background work must never compete with the voice loop for the processor.
NICE = "19"
# One line, and both streams of one run together: far beyond a real answer (the model is given
# 1500 characters of it), low enough that a runaway child cannot fill the memory.
LINE_MAX_BYTES = 1_048_576
OUTPUT_MAX_BYTES = 16_777_216
# What a run's log record keeps of what it said: the tail of its failure detail, and of stderr.
ERROR_TAIL_CHARS = 300
STDERR_KEEP_CHARS = 500
# What is asked of a pipe in one read.
READ_CHUNK_BYTES = 65_536
# The failure detail when a cap was passed; the model is told the run gave no usable answer.
TOO_LARGE = "output too large"

log = logging.getLogger(__name__)


def argv(
    command: str,
    *,
    session: Profile,
    toolsets: str,
    max_turns: int,
    model: str | None = None,
    provider: str | None = None,
    query_file: str = "-",
    extra=(),
    resume: str | None = None,
) -> list[str]:
    """The arguments of one headless `hermes chat`: the prompt on stdin when `query_file` is "-",
    stream-json on stdout, the session as `profile` chose it; a resumed session keeps the title
    it was made with."""
    titled = session.title is not None and resume is None
    cmd = [
        command,
        "chat",
        "--query-file",
        query_file,
        "--format",
        "stream-json",
        "--source",
        session.source,
        *(["-c", session.title, "--create-if-missing"] if titled else []),
        "--max-turns",
        str(max_turns),
        "-t",
        toolsets,
    ]
    if provider:
        cmd += ["--provider", provider]
    if model:
        cmd += ["-m", model]
    return cmd + list(extra) + (["--resume", resume] if resume else [])


async def spawn(args: list[str], *, env: dict, cwd: str | None = None):
    """Start `args` in its own process group (so the whole group can be killed), niced, with
    stdin, stdout and stderr piped; a cancel while it starts ends it (runs.start_child)."""
    return await start_child(["nice", "-n", NICE, *args], cwd=cwd, env=env)


def parse_stream(out: str) -> tuple[dict, list[str]]:
    """stream-json output -> (the first 'result' object, every 'text' string before it in order);
    lines that are not JSON objects are ignored, and so is all that follows the result: Hermes
    ends its run with it, so what comes after is a program the run left printing while the pipes
    were read."""
    result, texts = {}, []
    for line in out.splitlines():
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "text" and event.get("text"):
            texts.append(event["text"])
        elif event.get("type") == "result":
            return event, texts
    return result, texts


def went_well(result: dict, rc: int | None) -> bool:
    """Whether a run's first result line says it went well: its `exit_code`, else the process's
    exit status; the rule of every Hermes run's empty answer."""
    return bool(result) and result.get("exit_code", rc) == 0


async def run_session(
    kind: str,
    chosen: Profile,
    args: Callable[[Profile], list[str]],
    prompt: str,
    limit_s: float,
    *,
    env: dict,
    cwd: str | None,
    found: Callable[[str], None],
    every: Callable[[str], None] | None = None,
) -> JobResult:
    """run_job with the arguments `args` makes for the session `chosen`, telling `found` where a
    tracked one can be opened; when Hermes refuses a tracked session's title, once more as a
    hidden one. `every`, when given, is told the session of each run, hidden ones too."""

    def watching(profile: Profile) -> SessionWatch | None:
        tell_every = every
        if tell_every is None:
            return session_watch(profile, found)

        def told(session_id: str) -> None:
            tell_every(session_id)
            if profile.capture_id:
                found(session_id)

        return SessionWatch(told)

    watch = watching(chosen)
    turned = []  # a result event or a text on stdout: the run did turns

    def on_line(stream: str, line: str) -> None:
        if stream == "stdout" and not turned and any(parse_stream(line)):
            turned.append(True)
        if watch is not None:
            watch.on_line(stream, line)

    result = await run_job(args(chosen), prompt, limit_s, env=env, cwd=cwd, on_line=on_line)
    if watch is not None:
        watch.end(result.info.get("session_id"))
    taken = title_taken(result.info.get("stderr", ""), chosen, turned=bool(turned))
    if result.text is None and taken:
        hidden = hidden_instead(kind)
        again = watching(hidden)
        on_again = None if again is None else again.on_line
        result = await run_job(args(hidden), prompt, limit_s, env=env, cwd=cwd, on_line=on_again)
        if again is not None:
            again.end(result.info.get("session_id"))
    return result


class JobResult(NamedTuple):
    """One run: its answer (None without one), (fixed wording, detail for the log) of its failure
    (None with an answer), and the fields of its log record."""

    text: str | None
    error: tuple[str, str] | None
    info: dict


class TooLarge(Exception):
    """A line, or both streams together, went past its cap: the run gave no usable answer."""


OnLine = Callable[[str, str], object]


def _hand_on(on_line: OnLine | None, stream: str, line: bytes) -> None:
    if on_line is None:
        return
    try:
        on_line(stream, line.decode("utf-8", "replace"))
    except Exception as e:  # a watcher of the output never stops the run
        log.warning("on_line raised %s; reading goes on", type(e).__name__)


async def _read(pipe, stream: str, kept: bytearray, total: list[int], on_line) -> None:
    """Every line of `pipe` into `kept` and to `on_line`; `total` counts both streams."""
    line = b""
    while chunk := await pipe.read(READ_CHUNK_BYTES):
        total[0] += len(chunk)
        if total[0] > OUTPUT_MAX_BYTES:
            raise TooLarge
        kept += chunk
        *ended, line = (line + chunk).split(b"\n")
        if len(line) > LINE_MAX_BYTES or any(len(x) > LINE_MAX_BYTES for x in ended):
            raise TooLarge
        for x in ended:
            _hand_on(on_line, stream, x)
    if line:
        _hand_on(on_line, stream, line)


async def _feed(stdin, data: bytes) -> None:
    # A child that ends without reading all of its input is not an error, as for communicate().
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stdin.write(data)
        await stdin.drain()
    stdin.close()


async def read_run(proc, data: bytes, out: bytearray, err: bytearray, on_line=None) -> None:
    """Until Hermes has exited and its output is read, or a short while after its exit when
    something it left behind holds the pipes (runs.output_read)."""
    total = [0]
    parts = [
        asyncio.ensure_future(_feed(proc.stdin, data)),
        asyncio.ensure_future(_read(proc.stdout, "stdout", out, total, on_line)),
        asyncio.ensure_future(_read(proc.stderr, "stderr", err, total, on_line)),
    ]
    reading = asyncio.gather(*parts)
    try:
        await output_read(proc, reading)
    finally:
        for part in parts:
            part.cancel()
        await asyncio.gather(reading, *parts, return_exceptions=True)


async def _drain(pipe) -> None:
    while await pipe.read(READ_CHUNK_BYTES):
        pass


async def reap(proc) -> None:
    """After a kill: what is left in the pipes is dropped and the child reaped, but only for
    REAP_S (a descendant outside the group may hold the pipes), then our ends are let go."""
    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(REAP_S):
                await asyncio.gather(_drain(proc.stdout), _drain(proc.stderr))
                await proc.wait()
    finally:
        proc.close()


async def run_job(
    args: list[str],
    prompt: str,
    limit_s: float,
    *,
    env: dict,
    cwd: str | None,
    on_line: OnLine | None = None,
) -> JobResult:
    """Run `args` with `prompt` on stdin, reading stdout and stderr line by line as they come;
    each line goes to `on_line(stream, line)`. Past `limit_s` the run fails as "timed out", and
    when a line passes LINE_MAX_BYTES or both streams together pass OUTPUT_MAX_BYTES as "output
    too large" (told to the model as no usable answer). However the run ends (an answer, a
    failure, either of those, or this call cancelled), Hermes' whole process group is killed
    (runs.kill_group). OSError when the process cannot be started."""
    proc = await spawn(args, env=env, cwd=cwd)
    out, err = bytearray(), bytearray()
    try:
        await asyncio.wait_for(read_run(proc, prompt.encode(), out, err, on_line), limit_s)
    except TimeoutError:
        return JobResult(None, (TIMEOUT, TIMEOUT), {})
    except TooLarge:
        return JobResult(None, (UNREADABLE, TOO_LARGE), {})
    finally:
        # Nova: however the run ends, the child is reaped even when a cancel lands in the kill's
        # wait (a kill interrupted by a cancel has already sent its SIGKILL)
        try:
            await kill_group(proc)
        finally:
            await reap(proc)
    said, complained = out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    d, texts = parse_stream(said)
    info = dict(
        rc=proc.returncode,
        session_id=d.get("session_id"),
        tokens=d.get("tokens"),
        ms=d.get("duration_ms"),
        stderr=complained[-STDERR_KEEP_CHARS:],
    )
    text = str(d.get("text") or (texts[-1] if texts else "")).strip()
    # Nova: a result line that says the run went well is the answer, an empty one too: what
    # follows it never counts, so it can neither fill the answer nor make it a failure
    if went_well(d, proc.returncode):
        return JobResult(text, None, info)
    error = run_failure(
        proc.returncode,
        proc.returncode != 0 or d.get("exit_code", 0) != 0,
        text,
        without_session_lines(complained).strip(),
        said.strip(),
        tail=ERROR_TAIL_CHARS,
        nice=True,
    )
    return JobResult(None, error, info)

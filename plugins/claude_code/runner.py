# Modified by the Nova project; see nova_core/CHANGES.md.
"""claude_code: the live harness hands a spoken task to Claude Code on this machine (headless
`claude -p`) and gets the result back as an async tool result, in the shape the model was trained on
for async tools: {task_id} at once, later {answer, task_id} (or {error, task_id}) inserted into the
conversation. task_status / cancel_task (training catalog) work on these tasks. All tasks of one
conversation continue the same Claude Code session (--resume) until reset_chat.

Claude Code runs as the logged-in claude.ai account (the subscription): the API key and the parent
Claude Code session's variables are removed from its environment. Its final message is written to be
read aloud (Nova: the hand-off instructions core sends, harness/handoff_jobs.py); the talker
summarises it again in one to three sentences.

Security: this is a shell on the machine. Core declares the tool only for a websocket that presents
the access key from SPEAKRAIL_ACCESS_KEY (?ck=...)."""

from __future__ import annotations

import asyncio
import json
import os
import time

from speakrail.plugin_api import child_env
from speakrail.plugin_api.runs import kill_group, output_read, start_child, write_record
from speakrail.plugin_api.wordings import (
    COULD_NOT_START,
    FAILED,
    TIMEOUT,
    UNREADABLE,
    exception_text,
    failed,
    run_failure,
)

CLAUDE_TOOL = "claude_code"
CLAUDE_TOOL_SPEC = {
    "domain": "background_ai",
    "mode": "async",
    "args": {"task": "string", "context?": "string"},
    "arg_descriptions": {
        "task": "the question or what to do, in full: the user's request with every detail they "
        "gave (names, paths, numbers)",
        "context": "anything relevant from the conversation that the request itself doesn't say",
    },
    "description": "Ask Claude a question or hand it a task. Claude is a powerful AI agent working "
    "on the user's computer: it can read and change files, run commands and programs, check the "
    "user's projects, experiments and servers, and search the web, and it remembers the earlier "
    "questions and tasks of this conversation. Use it whenever the user asks you to do, check or "
    "find out something on the computer or in their files, or asks for Claude; follow-up "
    "questions about its last answer go to it too. Async: returns a task_id at once; the result "
    "arrives later, possibly while someone is talking. Report it in one to three sentences, say "
    "it came from Claude, never read it verbatim, and don't add details it didn't give.",
}
CLAUDE_FACT = (
    "You can ask Claude, an AI agent that works on the user's computer but thinks with a hosted "
    "model in the cloud, questions or hand it tasks."
)
# Nova: the conversations whose Claude Code session is kept for --resume; the oldest goes first
RESUME_KEEP = 64
# Nova: the drawer's text for a run when no model is set
CLI_DEFAULT_SHOWN = "Claude Code's default model"
# Nova: what is asked of a pipe in one read
READ_CHUNK_BYTES = 65_536
# Nova: both streams of one run together, as the Hermes launcher's cap: far beyond a real answer
# (the model is given 1500 characters of it), low enough that a runaway child cannot fill the memory
OUTPUT_MAX_BYTES = 16_777_216
# Nova: the failure detail when the cap was passed; the model is told the run gave no usable answer
TOO_LARGE = "output too large"


class TooLarge(Exception):
    """Nova: both streams together went past OUTPUT_MAX_BYTES"""


def _child_env():
    # the subscription: no API key, other endpoint or other account set for Nova reaches it
    return child_env(drop_prefixes=("CLAUDE", "ANTHROPIC_"), drop_keys=("AI_AGENT",))


async def _read_all(pipe, into: bytearray, total: list[int]) -> None:
    while chunk := await pipe.read(READ_CHUNK_BYTES):
        total[0] += len(chunk)
        if total[0] > OUTPUT_MAX_BYTES:
            raise TooLarge
        into += chunk


def _parsed(out: bytes):
    """Nova: the first JSON value Claude Code printed; whatever follows it (a program it left
    printing while the pipes were read) is not part of the answer"""
    text = out.decode("utf-8", "replace").lstrip()
    try:
        return json.JSONDecoder().raw_decode(text)[0]
    except ValueError:
        return {}


async def _output(proc) -> tuple[bytes, bytes]:
    """Nova: stdout and stderr once Claude Code has exited, as communicate() gives them, without
    waiting more than runs.output_read allows for a program it left holding the pipes; TooLarge
    past OUTPUT_MAX_BYTES"""
    out, err, total = bytearray(), bytearray(), [0]
    parts = [
        asyncio.ensure_future(_read_all(proc.stdout, out, total)),
        asyncio.ensure_future(_read_all(proc.stderr, err, total)),
    ]
    reading = asyncio.gather(*parts)
    try:
        await output_read(proc, reading)
    finally:
        for part in parts:
            part.cancel()
        await asyncio.gather(reading, *parts, return_exceptions=True)
    return bytes(out), bytes(err)


async def _end(proc) -> None:
    """Nova: the run's whole group killed, then our ends of its pipes let go: a program it left
    outside its group may hold the child's ends open"""
    if proc is None:
        return
    try:
        await kill_group(proc)
    finally:
        proc.close()


class ClaudeTasks:
    """background Claude Code runs (Nova: the agent slot's provider, for every live session; core's
    task registry runs them: run(job) is one)"""

    tool, spec, fact = CLAUDE_TOOL, CLAUDE_TOOL_SPEC, CLAUDE_FACT

    def __init__(self, bin, log_dir=None, model=None, mode="auto", cwd="~", timeout_s=900.0):
        self.log_dir, self.model, self.mode, self.cwd, self.timeout_s = (
            log_dir,
            model,
            mode,
            os.path.expanduser(cwd),
            timeout_s,
        )
        self.bin = bin  # Nova: the program the `command` setting names, found by plugin.py
        # Nova: the Claude Code session each conversation continues, by its conversation_key
        self.sessions: dict[str, str] = {}

    @property
    def limit_s(self):
        """Nova: the longest a run takes by itself; the registry stops it a margin after this"""
        return self.timeout_s

    async def run(self, job):
        job.show(self.model or CLI_DEFAULT_SHOWN)
        tid, t, t0 = job.task_id, {"proc": None}, time.monotonic()
        resume = self.sessions.get(job.conversation_key)
        args = [
            self.bin,
            "-p",
            job.prompt,
            "--output-format",
            "json",
            "--permission-mode",
            self.mode,
            "--append-system-prompt",
            job.instructions,
        ]
        if self.model:
            args += ["--model", self.model]
        if resume:
            args += ["--resume", resume]
        result, rec = (
            None,
            # Nova: asked_in is the asking session's id, never its access key
            {
                "task_id": tid,
                "asked_in": job.session_id,
                # Nova: a private asker's words stay theirs: the log keeps only how long they were
                **({"task_chars": len(job.task)} if job.asker_private else {"task": job.task}),
                "resume": resume,
                "t_start": time.time(),
            },
        )
        try:
            # Nova: a cancel while it starts ends it too (runs.start_child)
            proc = t["proc"] = await start_child(
                args,
                cwd=self.cwd,
                env=_child_env(),
                stdin=asyncio.subprocess.DEVNULL,
            )
            out, err = await asyncio.wait_for(_output(proc), self.timeout_s)
            d = _parsed(out)
            if isinstance(d, list):  # this CLI prints every message; the last "result" one counts
                d = next(
                    (x for x in reversed(d) if isinstance(x, dict) and x.get("type") == "result"),
                    {},
                )
            if not isinstance(d, dict):
                d = {}
            rec.update(
                rc=proc.returncode,
                cost_usd=d.get("total_cost_usd"),
                turns=d.get("num_turns"),
                session_id=d.get("session_id"),
                stderr=err.decode("utf-8", "replace")[-500:],
            )
            if d.get("session_id"):
                self._keep(job.conversation_key, d["session_id"])
            text = str(d.get("result") or "").strip()
            if d and not d.get("is_error") and text:
                result = {"task_id": tid, "answer": text}  # Nova: core's registry cuts it
            else:
                result = failed(
                    rec,
                    tid,
                    *run_failure(
                        proc.returncode,
                        proc.returncode != 0 or bool(d.get("is_error")),
                        text,
                        err.decode("utf-8", "replace").strip(),
                        out.decode("utf-8", "replace").strip(),
                        tail=300,
                    ),
                )
        except TimeoutError:
            result = failed(rec, tid, TIMEOUT, TIMEOUT)
        except TooLarge:
            result = failed(rec, tid, UNREADABLE, TOO_LARGE)
        except asyncio.CancelledError:
            rec.update(cancelled=True)
            self._log(rec)
            raise
        except OSError as e:  # Nova: here only starting the program raises it
            result = failed(rec, tid, COULD_NOT_START, exception_text(e))
        except Exception as e:  # the conversation goes on
            result = failed(rec, tid, FAILED, exception_text(e))
        finally:
            # Nova: however the run ended, with everything it started; the record is written even
            # when a cancel lands in this wait (the cancel path logged its own above)
            try:
                await _end(t["proc"])
            finally:
                self._record(rec, result, t0)
        return {
            k: v for k, v in result.items() if k != "task_id"
        }  # Nova: the registry puts task_id first; a cancelled run raised above

    def _record(self, rec, result, t0):
        """the run's one record, written whether or not a cancel landed in the kill's wait"""
        if result is not None:
            rec.update(result=result, elapsed_s=round(time.monotonic() - t0, 1))
            self._log(rec)

    def _log(self, rec):
        write_record(self.log_dir, "claude_tasks.jsonl", rec)

    def _keep(self, key, session_id):
        """Nova: the conversation's session, now the newest; past RESUME_KEEP the oldest goes"""
        self.sessions.pop(key, None)
        self.sessions[key] = session_id
        while len(self.sessions) > RESUME_KEEP:
            del self.sessions[next(iter(self.sessions))]

    def forget(self, key):
        """reset_chat: the next task starts a new Claude Code session (running tasks finish and
        still report). Nova: the resume state of the conversation `key`, or of every conversation of
        the session `key` (`key#<n>`), goes."""
        for k in [k for k in self.sessions if k == key or k.startswith(key + "#")]:
            del self.sessions[k]

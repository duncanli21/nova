# Modified by the Nova project; see nova_core/CHANGES.md.
"""ask_frontier answered by Hermes Agent: the hermes plugin's `frontier`, moved here from core's
harness/hermes_frontier.py with its settings read from the plugin's table."""

from __future__ import annotations

import asyncio
import os
import re
import time

from speakrail.plugin_api import child_env
from speakrail.plugin_api.prompts import SYS
from speakrail.plugin_api.runs import kill_group, write_record
from speakrail.plugin_api.wordings import (
    COULD_NOT_START,
    FAILED,
    TIMEOUT,
    UNREADABLE,
    exception_text,
    failed,
    run_failure,
)

from . import launch, sessions

# The model a question goes to unless the frontier_model setting names one (as core's old default).
HAIKU = "claude-haiku-5-5"


def hermes_model_kwargs(model, provider) -> dict:
    """model/provider for launch.argv: pin the model: Hermes' own default may be a small local one
    with a short context. Default Haiku (the frontier_model setting overrides), provider the
    provider setting (anthropic), as for the hand-off."""
    return {"model": model or HAIKU, "provider": provider}


def _child_env():
    """Nova: as the helper's and the hand-off's child get it: no core or manifest secret, no
    NOVA_PLUGIN_* or moved variable, and none of Hermes' own session variables"""
    return child_env(drop_prefixes=launch.ENV_DROP, drop_keys=launch.ENV_DROP_KEYS)


# ask_frontier answered by Hermes Agent (`frontier = true`): a fresh `hermes chat` per question,
# web toolset only (it can check facts; no files, no shell), and the hosted runner's result shape
# (answer + confidence), so the model cannot tell which answered.

# Nova: the hosted runner's numbers, kept by the Hermes frontier so it needs nothing of the hosted
# runner's module
HERMES_TIMEOUT_S = {"quick": 90, "standard": 240, "deep": 600}  # one run's time limit per depth
# Nova: the turns one question may take: room to check a fact, a stop for a loop
MAX_TURNS = 8
SESSION_KIND = "frontier"  # Nova: its `session_<kind>` setting
# Where the answer names its confidence, on the last line, as SYS asks it to.
CONFIDENCE = re.compile(r"\n?\s*confidence:\s*(high|medium|low)\W*$", re.I)


class HermesFrontier:
    limit_s = HERMES_TIMEOUT_S[
        "deep"
    ]  # Nova: one run at the deepest depth's limit; the registry stops it a margin after
    open_command = sessions.OPEN_COMMAND  # Nova: where a tracked question's session opens

    def __init__(self, bin, log_dir=None, *, toolsets, model, provider, profile):
        self.log_dir, self.model = log_dir, "hermes"
        self.bin = bin
        self.toolsets = toolsets
        self.frontier_model, self.provider = model, provider
        self.profile = profile  # Nova: (label, task_id, private) -> its session (plugin.py)

    async def ask(self, job):
        job.show(self.model)
        tid, depth, t0 = job.task_id, job.depth, time.monotonic()
        rec = {
            "task_id": tid,
            "asked_in": job.session_id,  # Nova: the asking session's id, never its access key
            # Nova: a private asker's words stay theirs: the log keeps only how long they were
            **(
                {"question_chars": len(job.question)}
                if job.asker_private
                else {"question": job.question}
            ),
            "depth": depth,
            "model": "hermes",
            "t_start": time.time(),
        }
        proc = None
        try:
            session = self.profile(job.label, tid, job.asker_private)  # Nova: a guest's: hidden
            while True:  # Nova: at most twice: a tracked session's title taken, then hidden
                argv = launch.argv(
                    self.bin,
                    session=session,
                    toolsets=self.toolsets,
                    max_turns=MAX_TURNS,
                    **hermes_model_kwargs(self.frontier_model, self.provider),
                )
                proc = await launch.spawn(argv, env=_child_env(), cwd=os.path.expanduser("~"))
                out, err = bytearray(), bytearray()
                try:
                    await asyncio.wait_for(
                        launch.read_run(proc, (SYS + "\n\n" + job.prompt).encode(), out, err),
                        HERMES_TIMEOUT_S[depth],
                    )
                finally:
                    # Nova: however the question ends, an answer included, its whole group goes
                    try:
                        await kill_group(proc)
                    finally:
                        await launch.reap(proc)
                said = err.decode("utf-8", "replace")
                turned = any(launch.parse_stream(out.decode("utf-8", "replace")))
                if proc.returncode == 0 or not sessions.title_taken(said, session, turned=turned):
                    break
                session = sessions.hidden_instead(SESSION_KIND)
            d, _ = launch.parse_stream(out.decode("utf-8", "replace"))
            # Nova: read at the end: the question's output is only read when it has finished
            watch = sessions.session_watch(session, job.found_session)
            sessions.watched_at_end(watch, said, d.get("session_id"), started=bool(out.strip()))
            text = str(d.get("text") or "").strip()
            m = CONFIDENCE.search(text)
            conf = m.group(1).lower() if m else None
            if m:
                text = text[: m.start()].strip()
            rec.update(rc=proc.returncode, tokens=d.get("tokens"), ms=d.get("duration_ms"))
            result = (
                {
                    "task_id": tid,
                    "answer": text,  # Nova: core's registry cuts it
                    **({"confidence": conf} if conf else {}),
                }
                # Nova: a result line that says the question went well is the answer, an empty
                # one too: what follows it never counts
                if text or launch.went_well(d, proc.returncode)
                else failed(
                    rec,
                    tid,
                    *run_failure(
                        proc.returncode,
                        proc.returncode != 0 or d.get("exit_code", 0) != 0,
                        "",
                        sessions.without_session_lines(said).strip(),
                        out.decode("utf-8", "replace").strip(),
                        tail=200,
                        nice=True,
                    ),
                )
            )
        except launch.TooLarge:  # Nova: the launcher's caps, as for the hand-off
            result = failed(rec, tid, UNREADABLE, launch.TOO_LARGE)
        except asyncio.CancelledError:
            rec.update(cancelled=True)
            self._log(rec)
            raise
        except TimeoutError:
            result = failed(rec, tid, TIMEOUT, "timeout")
        except OSError as e:  # Nova: here only starting the program raises it
            result = failed(rec, tid, COULD_NOT_START, exception_text(e, 200))
        except Exception as e:  # the conversation goes on
            result = failed(rec, tid, FAILED, exception_text(e, 200))
        rec.update(result=result, elapsed_s=round(time.monotonic() - t0, 1))
        self._log(rec)
        return {
            k: v for k, v in result.items() if k != "task_id"
        }  # Nova: the registry puts task_id first

    def _log(self, rec):
        write_record(self.log_dir, "frontier_tasks.jsonl", rec)

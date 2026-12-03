# Speakrail's Hermes runner (harness/claude_tool.py), modified by the Nova project; see
# nova_core/CHANGES.md.
"""The claude_code hand-off answered by Hermes Agent: the hermes plugin's `agent`, moved here from
core's harness/hermes_tasks.py with its settings read from the plugin's table."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from speakrail.plugin_api import child_env
from speakrail.plugin_api.runs import write_record
from speakrail.plugin_api.wordings import (
    COULD_NOT_START,
    FAILED,
    TIMEOUT,
    UNREADABLE,
    exception_text,
    failed,
)

from . import launch, sessions, stop
from .resume import Resumes

if TYPE_CHECKING:
    from .code import HermesCode

log = logging.getLogger(__name__)

# The tool the model was trained to hand tasks to, whichever agent answers it.
HANDOFF_TOOL = "claude_code"
# The trained claude_code declaration, copied from core's: plugins cannot import each other, and
# the claude_code plugin ships the same copy. tests/test_prompt_golden.py pins it to
# tools_full.json.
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
# What users call the agent here: the one place the display name is written. Without it the model,
# which only reads "Claude", denies having a "Hermes" when the user names it.
AGENT_NAME = "Hermes"
NAMES_CLAUSE = f"The user may also call it {AGENT_NAME}, {AGENT_NAME} Agent or the agent."
# The trained spec plus that clause before "Async:", so every other word stays as trained.
HERMES_TOOL_SPEC = {
    **CLAUDE_TOOL_SPEC,
    "description": CLAUDE_TOOL_SPEC["description"].replace(" Async:", f" {NAMES_CLAUSE} Async:", 1),
}
assert HERMES_TOOL_SPEC["description"] != CLAUDE_TOOL_SPEC["description"]
# Fact 4 of the old --claude path, moved here from core's handoffs.py with the runner. The model
# is told the agent thinks with a hosted model, so it does not present a hand-off as staying local;
# the provider comes from the `provider` setting, as Hermes is configured.
HANDOFF_FACT = (
    "You can ask Claude, an AI agent that works on the user's computer but thinks with "
    "{provider_phrase}, questions or hand it tasks. " + NAMES_CLAUSE
)
PROVIDER_PHRASE = "a hosted model from {provider}"
NO_PROVIDER_PHRASE = "a hosted model in the cloud"


def handoff_fact(provider: str) -> str:
    phrase = PROVIDER_PHRASE.format(provider=provider) if provider else NO_PROVIDER_PHRASE
    return HANDOFF_FACT.format(provider_phrase=phrase)


# The same tool backed by Hermes Agent: its name and spec stay claude_code (trained).
# Nova: the most turns one run may take: room for a multi-step task, a stop for a loop
MAX_TURNS = 30
# Nova: the hand-off's `session_<kind>` setting, and what the title of an escalated run adds
SESSION_KIND = "handoff"
ESCALATED_TITLE = "sonnet"
# Nova: Hermes refuses a resume with these before any turn (fact 5): 2 when a creation flag
# differs, 3 when a gateway crash left the session `unknown`
RESUME_REFUSED = (2, 3)
# run_job's errors for the kills that leave the gateway's turn running, by the stop's cause word;
# every other failure ended the turn itself.
KILLS = {
    (TIMEOUT, TIMEOUT): stop.BUDGET,
    (UNREADABLE, launch.TOO_LARGE): stop.OUTPUT,
}
# Nova: a code job's answer when none is served (design 5.4: no stop helper was found)
UNSUPPORTED = "unsupported"


def hermes_drawer_text(model, setting):
    """Nova: what the drawer shows for a running task, as drawer_text says it"""
    return str(model or setting or "haiku, then sonnet")


HERMES_MODELS = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}
# spoken names -> tier; "sonnets"/"sonet" are plausible ASR slips for "sonnet", "haikus" a plural.
# Opus only when named.
_MODEL_WORDS = re.compile(r"\b(opus|sonnets?|sonet|haikus?)\b", re.I)
ESCALATE_SYS = (
    " You are the cheap first-line model. If the task needs deep reasoning, writing or debugging "
    "code, a long "
    "multi-step investigation, or you are unsure you can do it well, reply with exactly one "
    "line: "
    "ESCALATE: <one-sentence reason> and nothing else, before doing much work. Simple lookups, "
    "quick "
    "status checks and short factual answers you do yourself."
)


def hermes_default_tier(setting):
    m = setting
    return m or HERMES_MODELS["haiku"]


def named_model(task, conversation=""):
    """the model the user asked for by name (task text first, then the last user words), or None"""
    for text in (task, (conversation or "")[-300:]):
        ms = _MODEL_WORDS.findall(text or "")
        if ms:
            w = ms[-1].lower()
            return HERMES_MODELS[
                "opus" if w == "opus" else "haiku" if w.startswith("haiku") else "sonnet"
            ]
    return None


def hermes_model_kwargs(model, setting, provider) -> dict:
    """model/provider for launch.argv: pin the model: Hermes' own default may be a small local one
    with a short context. Default Haiku (the agent_model setting overrides), provider the provider
    setting (anthropic)."""
    return {"model": model or hermes_default_tier(setting), "provider": provider}


def _child_env():
    """Nova: as the helper's child gets it: no core or manifest secret, no NOVA_PLUGIN_* or moved
    variable, and none of Hermes' own session variables"""
    return child_env(drop_prefixes=launch.ENV_DROP, drop_keys=launch.ENV_DROP_KEYS)


class HermesTasks(Resumes):
    """claude_code tasks run by `hermes chat` (prompt on stdin, stream-json out, --resume across
    one live session, per model). Haiku first; it may answer ESCALATE: <reason>, then (or on
    error/timeout) the task is re-run on Sonnet. Restricted toolsets (no terminal / code execution
    / clarify), so nothing can wait on an approval prompt."""

    tool, spec = HANDOFF_TOOL, HERMES_TOOL_SPEC
    open_command = sessions.OPEN_COMMAND

    def __init__(
        self,
        bin,
        log_dir=None,
        cwd="~",
        timeout_s=300.0,
        *,
        model,
        toolsets,
        provider,
        profile: Callable[[str, str, bool], sessions.Profile],
        stop_helper: stop.Runner | None = None,
        code: HermesCode | None,
    ):
        budget = timeout_s
        self.log_dir = log_dir
        self.cwd = os.path.expanduser(cwd)
        self.timeout_s = budget
        self.budget = budget
        self.bin = bin
        self.model, self.toolsets, self.provider = model, toolsets, provider
        self.fact = handoff_fact(provider)
        # Nova: (label, task_id, private) -> the hand-off's session (plugin.py)
        self.profile = profile
        # Nova: Hermes' Python and install folder, which ask the gateway to stop a cancelled
        # tracked run's turn (stop.py); None: the turn is left running, as the killed client
        # leaves it
        self.stop_helper = stop_helper
        self.code = code  # Nova: what runs a code job (code.HermesCode); None: none is served
        self.purposes = ("answer", "code") if code is not None else ("answer",)
        super().__init__()

    @property
    def limit_s(self):
        """Nova: a run may escalate once, and each of its two runs has the whole budget"""
        return 2 * self.timeout_s

    def _args(self, model, chosen, resume) -> list[str]:
        return launch.argv(
            self.bin,
            session=chosen,
            toolsets=self.toolsets,
            max_turns=MAX_TURNS,
            **hermes_model_kwargs(model, self.model, self.provider),
            resume=resume,
        )  # --run-budget is rejected by the gateway CLI: the budget is our timeout

    async def _exec(self, key, instructions, prompt, model, sys_extra, resume, session, found):
        """one hermes job's run -> (text, (wording, detail) of its failure, rec fields); a
        refused resume runs once more in a new session; run_job kills the group on cancel.
        Nova: a tracked new session whose title is then taken runs a third time, hidden
        (`run_session`): at most three starts, and Hermes refused the first two before any turn,
        so the job still runs once"""

        def once(resume):
            def args(chosen):
                return self._args(model, chosen, resume)

            return launch.run_session(
                SESSION_KIND,
                session,
                args,
                instructions + sys_extra + "\n\n" + prompt,
                self.timeout_s,
                env=_child_env(),
                cwd=self.cwd,
                found=found,
            )

        if resume is not None:
            self.held[resume] = self.held.get(resume, 0) + 1
        try:
            text, error, info = await once(resume)
        finally:
            if resume is not None and (left := self.held.pop(resume) - 1):
                self.held[resume] = left
        if resume is not None and text is None and info.get("rc") in RESUME_REFUSED:
            # no turn ran (fact 5), so not a re-run: the same job, profile and prompt
            log.info("resume refused (exit %s), started a new session", info["rc"])
            # Nova: the refused id is never tried again, even if the new session fails too (a
            # newer one another job kept meanwhile stays)
            if self.sessions.get((key, model), (None, None))[0] == resume:
                del self.sessions[(key, model)]
            refused = info["rc"]
            text, error, info = await once(None)
            # Nova: the record says why its `session_id` is not the `resume` it names
            info = {**info, "resume_refused": refused}
        if info.get("session_id"):
            self.keep((key, model), info["session_id"], self._policy(model))
        return text, error, info

    async def run(self, job):
        if job.purpose == "code":  # Nova: no resume, no escalation, no hand-off instructions
            return await self.code.run(job, self.limit_s) if self.code else {"error": UNSUPPORTED}
        # Nova: each session's stop, asked once per run: a cheaper run's after its budget kill
        # goes on while Sonnet runs, so two budgets and their stops fit the registry's margin, and
        # a cancel during a stop sees that one through; however the job ends, each is seen
        # through (bounded, stop.STOP_LIMIT_S)
        stops: dict[str, asyncio.Future] = {}
        try:
            return await self._run(job, stops)
        finally:
            for pending in list(stops.values()):
                await pending

    def _ask(self, stops: dict, session_id: str, cause: str) -> asyncio.Future:
        """Nova: the stop of `session_id`, started by the first of the run's ends that asks"""
        if session_id not in stops:
            stops[session_id] = asyncio.ensure_future(self._stop_turn(session_id, cause))
        return stops[session_id]

    async def _stop_turn(self, session_id: str, cause: str) -> str:
        return await stop.stop_turn(self.stop_helper, session_id, env=_child_env(), cause=cause)

    def _killed(self, error, live) -> str | None:
        """Nova: the cause word when run_job killed the run, at its budget or for its output's
        size, and its turn can be asked to stop: the same rule as a cancel's (a tracked run whose
        session was named, the stop on)"""
        if not (live and self.can_stop):
            return None
        return KILLS.get(error)

    @property
    def can_stop(self) -> bool:
        return self.stop_helper is not None

    async def _run(self, job, stops: dict[str, asyncio.Future]):
        hint = named_model(job.task, job.conversation)
        job.show(hermes_drawer_text(hint, self.model))
        tid, key, t0, prompt = job.task_id, job.conversation_key, time.monotonic(), job.prompt
        first = hint or hermes_default_tier(self.model)
        sonnet = HERMES_MODELS["sonnet"]
        # only the default (Haiku-tier) first-line run may escalate; an explicit choice or an
        # agent_model setting is final
        can_escalate = not hint and first == HERMES_MODELS["haiku"]
        resume = self._resume(key, first)
        # Nova: the session of the run going on, once Hermes names it: only a tracked run's is
        # told (sessions.session_watch), and it is the one a cancel asks Hermes to stop
        live: list[str] = []

        def found(session_id):
            live[:] = [session_id]
            job.found_session(session_id)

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
                "runner": "hermes",
                "model": first,
            },
        )
        try:
            text, error, info = await self._exec(
                key,
                job.instructions,
                prompt,
                first,
                ESCALATE_SYS if can_escalate else "",
                resume,
                self.profile(job.label, tid, job.asker_private),  # Nova: a guest's: hidden
                found,
            )
            rec.update(info)
            # Nova: a program that would not start asked no model, so escalating would spend on
            # nothing
            asked = error is None or error[0] != COULD_NOT_START
            escalates = bool(text) and text.lstrip().upper().startswith("ESCALATE")
            if can_escalate and asked and (error or escalates):
                # Nova: a failure is passed on as its fixed wording; an ESCALATE line is the
                # model's own words
                reason = error[0] if error else text.strip()[:300]
                rec.update(
                    escalated_from=first,
                    escalate_reason=reason,
                    **({"escalate_detail": error[1]} if error else {}),
                )
                # Nova: the plain wording is the verb already; "failed (failed)" told nothing
                told = "failed" if reason == FAILED else f"failed ({reason})"
                why = (
                    "A cheaper model tried this first and "
                    f"{told if error else 'said: ' + reason}. "
                    "Do the task properly."
                )
                # Nova: before the run, so a cancel during it is logged as Sonnet's, and none of
                # the cheaper model's numbers or stderr are read as Sonnet's
                rec.update(
                    model=sonnet,
                    resume=None,
                    rc=None,
                    session_id=None,
                    tokens=None,
                    ms=None,
                    stderr="",
                )
                # a fresh session, so a title of its own (titles are unique)
                fresh = self.profile(job.label, f"{tid}, {ESCALATED_TITLE}", job.asker_private)
                again = (prompt + "\n\n" + why, sonnet, "", None, fresh, found)
                if cause := self._killed(error, live):
                    # Nova: logged, not recorded: the record is Sonnet's run's
                    self._ask(stops, live[0], cause)
                live.clear()  # Nova: the cheaper model's run has ended
                text, error, info = await self._exec(key, job.instructions, *again)
                rec.update(info)
            if cause := self._killed(error, live):
                # Nova: the group is killed, but the gateway goes on with the turn, as after a
                # cancel; the record names the session stopped, which no result line gave. A
                # cancel meanwhile leaves the stop going and records it in a cancel's order
                reason = await asyncio.shield(self._ask(stops, live[0], cause))
                rec["session_id"] = live[0]
                rec["stop"] = reason
            # Nova: an empty answer too, as Hermes' result line gave it; core's registry cuts it
            result = {"task_id": tid, "answer": text} if error is None else failed(rec, tid, *error)
        except asyncio.CancelledError:
            rec.update(cancelled=True, elapsed_s=round(time.monotonic() - t0, 1))
            try:
                if live and self.can_stop:
                    # Nova: the run's group is killed by now, but Hermes' gateway goes on with
                    # the turn it accepted unless asked to stop it; bounded (stop.STOP_LIMIT_S).
                    # The record names the session stopped: no result line gave it one. A stop
                    # a budget kill already asked is the one seen through
                    rec["session_id"] = live[0]
                    rec["stop"] = await self._ask(stops, live[0], stop.CANCEL)
            finally:
                self._log(rec)
            raise
        except OSError as e:  # Nova: here only starting the program raises it
            result = failed(rec, tid, COULD_NOT_START, exception_text(e))
        except Exception as e:  # the conversation goes on
            result = failed(rec, tid, FAILED, exception_text(e))
        rec.update(result=result, elapsed_s=round(time.monotonic() - t0, 1))
        self._log(rec)
        return {
            k: v for k, v in result.items() if k != "task_id"
        }  # Nova: the registry puts task_id first

    def _log(self, rec):
        write_record(self.log_dir, "claude_tasks.jsonl", rec)

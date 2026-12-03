"""Code jobs (an `AgentJob` whose purpose is "code") run by Hermes Agent: one `hermes chat` session
of kind `improve` in the job's folder. agent.py's `HermesTasks.run` sends them here."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping

from speakrail.plugin_api import AgentJob, slots
from speakrail.plugin_api.runs import write_record
from speakrail.plugin_api.wordings import COULD_NOT_START, FAILED

from . import launch, sessions, stop
from .agent import KILLS, _child_env

log = logging.getLogger(__name__)

# The kind of job: its `session_improve` setting, and the word a title clash is logged with.
CODE_KIND = "improve"
# The most turns `improve_max_turns` may give a code job: a long fix, and still a stop for a loop.
CODE_TURNS_MAX = 200
TURNS_REASON = f"`improve_max_turns` must be a whole number from 1 to {CODE_TURNS_MAX}"
# A code job's record: when and how it ended, never its prompt or its folder. Its keys:
# task_id, tier, model, t_start, elapsed_s, outcome ("answer", "error" or "cancelled").
LOG_FILE = "code_tasks.jsonl"
# plugin_api.AGENT_TIERS -> the setting naming its model
TIER_MODELS = {"default": "improve_model", "strong": "improve_model_strong"}


def turns_problem(config: Mapping) -> str | None:
    """Why `improve_max_turns` cannot be used, naming the key and never the value."""
    turns = config["improve_max_turns"]
    if type(turns) is not int or not 1 <= turns <= CODE_TURNS_MAX:
        return TURNS_REASON
    return None


class HermesCode:
    """A code job: the job's prompt alone on stdin (no hand-off instructions), no Haiku-first
    escalation and no resume; the model by the job's tier, the turns and toolsets the `improve_*`
    settings give, and the job's limit, else the provider's."""

    def __init__(
        self,
        bin: str,
        *,
        log_dir: str,
        config: Mapping,
        provider: str,
        profile: Callable[[str, str, bool], sessions.Profile],
        stop_helper: stop.Runner,
    ):
        self.bin = bin
        self.log_dir = log_dir
        self.config = config
        self.provider = provider
        self.profile = profile
        # what asks Hermes' gateway to stop a cancelled or killed job's turn (stop.runner, with
        # stop_on_cancel taken as on); without one, plugin.py builds no HermesCode
        self.stop_helper = stop_helper

    async def run(self, job: AgentJob, default_limit_s: float) -> dict:
        config = self.config
        # an unknown tier is the caller's text, of any length: "" stands for it
        tier = job.tier if job.tier in TIER_MODELS else ""
        rec = {"task_id": job.task_id, "tier": tier, "model": "", "t_start": time.time()}
        t0 = time.monotonic()
        if not tier:  # a model would be guessed for it: nothing starts
            log.warning("a code job of an unknown tier was refused")
            self._log(rec, t0, "error")
            return {"error": FAILED}
        model = rec["model"] = config[TIER_MODELS[job.tier]]

        def args(chosen: sessions.Profile) -> list[str]:
            return launch.argv(
                self.bin,
                session=chosen,
                toolsets=config["improve_toolsets"],
                max_turns=config["improve_max_turns"],
                model=model or None,
                provider=self.provider or None,
            )

        limit_s = min(job.limit_s or default_limit_s, slots.TASK_LIMIT_MAX_S)
        # the session of the run going on, once Hermes names it, hidden or tracked: its stop's;
        # only a tracked one (never a private asker's, sessions.profile) reaches found_session
        live: list[str] = []

        def named(session_id: str) -> None:
            live[:] = [session_id]

        try:
            text, error, _ = await launch.run_session(
                CODE_KIND,
                self.profile(job.label, job.task_id, job.asker_private),
                args,
                job.prompt,
                limit_s,
                env=_child_env(),
                cwd=job.workdir,
                found=job.found_session,
                every=named,
            )
            if live and (cause := KILLS.get(error)):
                await self._stop(live.pop(), cause)  # popped: a cancel meanwhile asks no more
            result = {"answer": text} if error is None else {"error": error[0]}
        except asyncio.CancelledError:
            try:
                if live:
                    await self._stop(live.pop(), stop.CANCEL)
            finally:
                self._log(rec, t0, "cancelled")
            raise
        except OSError as e:  # here only starting the program raises it (its text names paths)
            log.warning("a code job could not start: %s", type(e).__name__)
            result = {"error": COULD_NOT_START}
        except Exception as e:  # the job's owner goes on; the type only, as for a start
            log.warning("a code job failed: %s", type(e).__name__)
            result = {"error": FAILED}
        self._log(rec, t0, "answer" if "answer" in result else "error")
        return result

    async def _stop(self, session_id: str, cause: str) -> None:
        """Killing the client leaves the turn Hermes' gateway accepted running, and a code job's
        turn edits files: it is asked to stop whatever `stop_on_cancel` says. Bounded
        (stop.STOP_LIMIT_S); a cancel meanwhile lets it finish."""
        ask = stop.stop_turn(self.stop_helper, session_id, env=_child_env(), cause=cause)
        await asyncio.shield(asyncio.ensure_future(ask))

    def _log(self, rec: dict, t0: float, outcome: str) -> None:
        """the job's record, the same keys in the same order whatever its outcome"""
        rec.update(elapsed_s=round(time.monotonic() - t0, 1), outcome=outcome)
        write_record(self.log_dir, LOG_FILE, rec)

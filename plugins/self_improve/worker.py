"""The worker: the prompt it is given, its run as a code job on the agent (one job at a time, from
the server's context), and the queue runner around it."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import time
from pathlib import Path

from speakrail.plugin_api import NO_SESSION_ID, AgentJob, TaskRefused, child_env

from . import gate_env, service
from .announce import deliver
from .gate import gate, parse_sort
from .jobs import (
    ACTIVE,
    _archive,
    _pick_tier,
    _result_for_voice,
    _write,
    all_jobs,
    jdir,
    load,
    save,
    set_status,
)
from .live import _git, check_worktree, head_of, live_snapshot
from .persona import persona_snapshot, seed_persona

# The worker prompt's template; it names no path or persona of a machine.
TEMPLATE = str(Path(__file__).resolve().parent / "PROMPT.md")
# Why a job failed when no agent here runs code jobs: none serves them, or the start was refused.
NO_AGENT = "no agent here can run code jobs"
# A job a restart stopped runs once more; stopped again it fails, so it is reported only once.
MAX_ATTEMPTS = 2
# Why it failed then: the wording core's task store gives a task a restart stopped.
INTERRUPTED = "stopped by a restart"

# Where things are, one path from the repo root per line ({name}: the assistant's name).
_H = "nova_core/src/speakrail/harness"
FILEMAP = (
    f"- `{_H}/session.py`: MicroSession, the live harness: the turn-taking LLM decides every "
    "step; tool dispatch (`_run_tool`), async results, wake gate hooks. Its turn-taking sentences "
    "(`_BEHAVIOUR`) are trained: leave them.\n"
    f"- `{_H}/persona.py` and `.persona/<name>.md`: {{name}}'s personality (identity, tone, "
    "humour, answer length) is a plain-text file per persona, read at each conversation start. "
    "This worktree holds a COPY of those files in `.persona/` (git-ignored: do not commit it). To "
    "change how she sounds, edit the copy there; the gate diffs it against her live file and the "
    "user approves it like code. Never put personality wording in session.py.\n"
    "- `nova_core/src/speakrail/config.py`: the one place that reads settings (CFG, environment "
    "variables, secret()); modules read CFG, not the process environment. Read it, never edit it.\n"
    f"- `{_H}/cascade.py`: base voice session: transport, ASR, turn head, TTS streaming, playback "
    "clock.\n"
    f"- `{_H}/server.py`: aiohttp web server and websocket entry, startup of engines.\n"
    f"- `{_H}/tools.py`: core's own tools: ToolBox (`t_<name>` methods), LOCAL_TOOLS / CAT "
    "catalog. A plugin declares its tools in its own `plugin.py`.\n"
    f"- `{_H}/data/tools_catalog.json`: the training catalog of tool specs (descriptions are read "
    "by the model; do not rename tools).\n"
    f"- `{_H}/toolschema.py`: catalog shorthand -> JSON Schema tool declarations.\n"
    f"- `{_H}/house.py`: the one door through which core reaches lists and the phone push (plugin "
    "slots: a plugin fills them).\n"
    f"- `{_H}/when.py`: home timezone and the spoken-date parser.\n"
    f"- `{_H}/async_results.py`: subscribe/publish for results that arrive outside a turn "
    "(timers, reminders, self-improvement).\n"
    f"- `{_H}/summarise.py`: summarise-instead-of-reset (background summary at 80 % of max_ctx; "
    "the session swaps its context, falls back to the reset).\n"
    f"- `{_H}/wake.py`: wake-word gate.\n"
    f"- `{_H}/protocol.py`: how the live context is built (shared with training tapes; changes "
    "here alter model behaviour: avoid).\n"
    f"- `{_H}/llm_engine.py`: HTTP calls to the LLM.\n"
    f"- `{_H}/tts.py`: TTS workers.\n"
    f"- `{_H}/phrase_cache.py`: pre-rendered first segments.\n"
    f"- `{_H}/backchannel.py`: backchannel detector.\n"
    f"- `{_H}/stub.py`: StubSession (no models).\n"
    f"- `{_H}/tokens_v1.py`: frozen token registry (do not touch).\n"
    f"- `{_H}/web/`: browser UI (app.js, index.html, style.css).\n"
    "- `nova_core/src/speakrail/plugin_api/`: the only API a plugin may import (read it, never "
    "edit it).\n"
    "- `plugins/timers/timers.py`: timers.\n"
    "- `plugins/system_check/checks.py`: the fixed read-only system_check commands.\n"
    "- `plugins/memory/facts.py`: remember / recall / forget / recall_conversations, fact "
    "extraction through the helper slot (ops against current facts).\n"
    "- `plugins/memory/store.py`: the SQLite memory store (facts with a person each, FTS recall, "
    "supersede keeps history; digests).\n"
    "- `plugins/memory/digests.py`: per-conversation digests (at close) and the "
    "recent-conversations prompt block.\n"
    "- `plugins/memory/continuity.py`: raw tail of the last conversation for reconnects < 30 min "
    "(older ones come from digests).\n"
    "- `plugins/places/places.py`: get_around (places, transit/walking/driving).\n"
    "- `plugins/claude_code/runner.py`: the claude_code hand-off tool with Claude Code as runner.\n"
    "- `plugins/hermes/agent.py`: the same hand-off with Hermes Agent as runner.\n"
    "- `plugins/fireworks/ask.py`, `plugins/hermes/frontier.py`: ask_frontier.\n"
    "- `plugins/self_improve/`: this self-improvement loop (job queue, worker, gate, install). "
    "Never edit it.\n"
)


# ------------------------------------------------------------------ prompt
def session_timeline(n: int = 60, sessions: str | None = None) -> str:
    """the last ~n relevant lines (user words, Nova's words, tool calls, errors) of the newest live
    session timeline"""
    root = sessions or service.current().sessions_dir
    try:
        dirs = sorted(d for d in os.listdir(root) if d.startswith("session-"))
    except OSError:
        return "(no session timeline)"
    keep = re.compile(
        r"\b(user |ASSISTANT|TOOL |error|Error|Traceback|tool result|task \w+ finished)"
    )
    for d in reversed(dirs):
        p = os.path.join(root, d, "timeline.live.txt")
        try:
            with open(p, errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        rel = [re.sub(r"\s+", " ", ln)[:260] for ln in lines if keep.search(ln)]
        if rel:
            return "\n".join(rel[-n:])
    return "(no session timeline)"


def check_cmd(job_dir: str, attempt: int) -> str:
    """the whole check, as the worker runs it from its worktree's root: in the gate's temp home,
    with its stand-ins first on PATH and the real uv cache (the gate's check_env)"""
    S, q = service.current(), shlex.quote
    home = gate_env.gate_home(Path(job_dir), attempt)
    return (
        f"HOME={q(str(home))} NOVA_HOME={q(str(home / '.nova'))} "
        f"PATH={q(str(S.ctx.data_dir / 'standins'))}:$PATH "
        f"UV_CACHE_DIR={q(gate_env.uv_cache(child_env()))} "
        f"PYTHON={q(S.py)} SPEAKRAIL_TOKENIZER_DIR={q(S.tokenizer)} nice -n 19 scripts/check.sh"
    )


def build_prompt(job: dict, template: str | None = None) -> str:
    with open(template or TEMPLATE) as f:
        t = f.read()
    slots = {
        "ISSUE": job["issue"].strip(),
        "DIAGNOSIS": (job.get("diagnosis") or "(none given)").strip(),
        "TIMELINE": job.get("timeline") or "(none)",
        "FILEMAP": FILEMAP.rstrip().replace("{name}", service.current().assistant_name),
        "BRANCH": job["branch"],
        "JOB_ID": job["id"],
        "CHECK_CMD": check_cmd(jdir(job["id"]), job.get("attempt", 1)),
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda m: slots.get(m.group(1), m.group(0)), t)


# ------------------------------------------------------------------ worker
async def _run_worker(job: dict, wt: str, prompt_file: str, model: str) -> dict:
    bad = check_worktree(wt, job["branch"])
    if bad:
        raise RuntimeError("refusing to launch the worker: " + bad)
    S, jid, found = service.current(), job["id"], {"session": ""}
    with open(prompt_file) as f:
        prompt = f.read()

    def found_session(session: str):
        # Kept in issue.json, so the job's agent session can be opened from its record.
        found["session"] = session
        j = load(jid)
        if j is not None:
            j["session"] = session
            save(j)

    t0 = time.monotonic()
    agent_job = AgentJob(
        task=job["issue"],
        context="",
        conversation="",
        prompt=prompt,
        instructions="",
        session_id=NO_SESSION_ID,
        session_key=f"improve:{jid}",
        conversation_key=f"improve:{jid}",
        label=job["issue"][:60],
        task_id=jid,
        show=lambda _: None,
        found_session=found_session,
        # A tracked agent session: self-improvement is the owner's own work, never hidden.
        asker_private=False,
        purpose="code",
        tier=model,
        workdir=wt,
        limit_s=S.worker_limit_s,
    )
    task = asyncio.ensure_future(S.ctx.tasks.start_code_job(agent_job))
    S.cur["task"] = task
    set_status(jid, "running")
    try:
        out = await task
    except TaskRefused:
        out = {"error": "refused"}
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():  # the runner itself is stopped (server stop)
            raise
        out = {"error": "cancelled"}  # improve_cancel cancelled the run
    finally:
        S.cur["task"] = None
    answer = out.get("answer") if isinstance(out.get("answer"), str) else None
    error = "" if answer is not None else str(out.get("error") or "failed")
    timed_out = error == "timed out"
    return {
        "rc": 0 if answer is not None else None if timed_out else 1,
        "timed_out": timed_out,
        "text": answer or "",
        "model": model,
        "elapsed_s": round(time.monotonic() - t0, 1),
        "result_event": {"session_id": found["session"]},
        "error": error,
    }


def _distrust_live_changes(g: dict, live0: str, persona0: str, d: str):
    """fail a gated job when the live checkout or the live persona files changed while it ran"""
    live1 = live_snapshot()
    if live1 != live0:  # nothing in the live checkout may change while a job runs
        g["checks"]["live_checkout"] = (
            f"CHANGED during the job ({live0.split(':')[1]} -> {live1.split(':')[1]})"
        )
        if g["status"] == "ready":
            g.update(
                status="failed",
                reason="the live checkout's uncommitted state changed while the job ran "
                "(the worker may have written outside its worktree, or someone edited "
                "it); not trusting this fix",
            )
    else:
        g["checks"]["live_checkout"] = "unchanged"
    if (
        persona_snapshot() != persona0
    ):  # the worker (or anyone) wrote the live persona files: only an approved install may
        g["checks"]["live_persona"] = "CHANGED during the job"
        shutil.rmtree(os.path.join(d, "persona"), ignore_errors=True)
        g.update(
            status="failed",
            reason="the live persona files changed while the job ran (the worker may have written "
            "outside its worktree); not trusting this fix",
        )
    else:
        g["checks"]["live_persona"] = "unchanged"


async def run_job(jid: str):
    job = load(jid)
    if job is None or job["status"] != "queued":
        return
    t0 = time.monotonic()
    d = jdir(jid)
    # A fresh path per run: a worker a restart orphaned may still write into the last one.
    wt = os.path.join(service.current().worktrees, f"nova-fix-{jid}-{job.get('attempt', 1)}")
    old = job.get("worktree")
    model = _pick_tier(job["issue"])
    res = {"status": "failed", "summary": "", "checks": {}}
    live0 = ""
    try:
        base = head_of(service.current().base_branch)
        if old and old != wt:
            _drop_worktree(old)
        job.update(
            base=base,
            branch=f"fix/{jid}",
            worktree=wt,
            model=model,
            status="running",
            started=time.time(),
        )
        save(job)
        if os.path.exists(wt):
            _drop_worktree(wt)
        # the branch is cut afresh from live: nothing of an earlier run carries over
        _git("branch", "-D", job["branch"])
        _git("worktree", "add", "-q", "-b", job["branch"], wt, base, check=True)
        live0 = live_snapshot()
        persona0 = persona_snapshot()
        seed_persona(wt)
        # what the prompt's check command names, ready for the worker's own run of the check
        gate_env.standins(service.current().ctx.data_dir)
        gate_env.fresh_home(gate_env.gate_home(Path(d), job.get("attempt", 1)))
        prompt = build_prompt(job)
        _write(os.path.join(d, "prompt.md"), prompt)
        w = await _run_worker(job, wt, os.path.join(d, "prompt.md"), model)
        res.update(worker=w)
        if jid in service.current().cancelled:
            return
        set_status(jid, "gating")
        if w["timed_out"] or (w["rc"] not in (0, None) and not w["text"]):
            sort, text = parse_sort(w["text"], persona_only=False)
            res.update(
                sort=sort,
                summary=(
                    text or ("The worker timed out." if w["timed_out"] else "The worker failed.")
                ),
                reason="worker timed out"
                if w["timed_out"]
                else NO_AGENT
                if w["error"] in ("unsupported", "refused")
                else f"worker exit code {w['rc']}",
            )
        else:
            g = await gate(job, wt)
            _distrust_live_changes(g, live0, persona0, d)
            # no code commit: only the persona copy can have changed
            sort, text = parse_sort(w["text"], persona_only=g.get("needs_restart") is False)
            res.update(g, sort=sort)
            res["summary"] = (text or g.get("reason") or "")[:600]
            if g["status"] != "ready":
                res["summary"] = (g.get("reason") or "") + (" " + text if text else "")
    except Exception as e:
        res.update(
            summary=f"The self-improvement job crashed: {type(e).__name__}: {e}"[:300],
            reason=repr(e)[:200],
        )
    if jid in service.current().cancelled:
        return
    res["elapsed_s"] = round(time.monotonic() - t0, 1)
    res["summary"] = (res.get("summary") or res.get("reason") or "no result")[:600]
    _write(os.path.join(d, "result.json"), res)
    job = (
        set_status(
            jid,
            res["status"],
            commit=res.get("commit", ""),
            **({"sort": res["sort"]} if "sort" in res else {}),
        )
        or job
    )
    await deliver(
        service.current(),
        _result_for_voice(job, res),
        phone_text=(
            f"{service.current().assistant_name} has a fix ready: "
            if res["status"] == "ready"
            else f"{service.current().assistant_name}'s fix failed: "
        )
        + res["summary"][:200]
        + (" Open a session to install it." if res["status"] == "ready" else ""),
    )


async def _loop():
    S = service.current()
    try:
        while True:
            q = [j for j in all_jobs() if j["status"] == "queued"]
            if not q:
                return
            S.cur["id"] = q[0]["id"]
            try:
                await run_job(q[0]["id"])
            except Exception as e:
                print(f"[self-improve] job {q[0]['id']} crashed: {e!r}", flush=True)
                set_status(q[0]["id"], "failed")
            S.cur["id"] = None
    finally:
        S.cur["id"] = None
        S.runner = None


def _drop_worktree(wt: str):
    """remove a job's earlier worktree, by git and then from disk; only under the worktrees dir"""
    root = os.path.realpath(service.current().worktrees)
    if not os.path.realpath(wt).startswith(root + os.sep):
        return
    _git("worktree", "remove", "--force", wt)
    if os.path.exists(wt):
        shutil.rmtree(wt, ignore_errors=True)
    _git("worktree", "prune")  # git forgets a tree removed from disk, so its branch can go


def _fail_interrupted(j: dict):
    res = {"status": "failed", "summary": INTERRUPTED, "checks": {}, "reason": INTERRUPTED}
    _write(os.path.join(jdir(j["id"]), "result.json"), res)
    job = set_status(j["id"], "failed") or j
    _archive(job)
    service.current().ctx.spawn(
        deliver(
            service.current(),
            _result_for_voice(job, res),
            phone_text=f"{service.current().assistant_name}'s fix failed: {INTERRUPTED}",
        )
    )


def start():
    """server startup: jobs that were mid-run when the server restarted go back in the queue, once;
    the queue resumes"""
    # The worker's process group is the agent's, unknown here: the requeued job runs afresh, in a
    # new worktree.
    for j in all_jobs():
        if j["status"] not in ACTIVE:
            continue
        attempt = j.get("attempt", 1)
        if attempt < MAX_ATTEMPTS:
            set_status(j["id"], "queued", attempt=attempt + 1)
        else:
            _fail_interrupted(j)
    if any(j["status"] == "queued" for j in all_jobs()):
        service.current().kick()

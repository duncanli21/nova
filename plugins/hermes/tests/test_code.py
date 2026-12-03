"""Code jobs (purpose "code") run by the hermes plugin's agent: a Hermes session of kind
`improve`, in the job's folder, with the job's prompt alone, the scrubbed child environment and
the job's limit. Every child is a plugin_api.testing.FakeCLI named by the `command` setting, so the
refusing stand-in on PATH and the real `hermes` are never run."""

import asyncio
import dataclasses
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api import PluginError, slots
from speakrail.plugin_api.testing import (
    DEFAULT_ASSISTANT_NAME,
    FakeCLI,
    FakeContext,
    load_plugin,
    run,
)

from .conftest import hermes_child_drops, hermes_stream

FOLDER = Path(__file__).resolve().parent.parent
NOW = 1_764_000_000.0  # a fixed moment for the titles
MINUTE = time.strftime("%Y-%m-%d %H:%M", time.localtime(NOW))
TASK = "fix the wake word"
PROMPT_MARK = "p9-sentinel the worker's whole prompt"
FINAL = "20261128_140501_ef34gh"
DEFAULT_MODEL, STRONG_MODEL = "model-default-x", "model-strong-y"
# one variable of each kind a Hermes child loses; the manifest secret one a shipped manifest names
DROPS = {
    **{kind: name for kind, name in hermes_child_drops().items() if kind != "manifest secret"},
    "manifest secret": "HA_TOKEN",
    "a plugin's token": "NOVA_PLUGIN_X_TOKEN",
}
CLASH = "Title '{title}' is already in use by session 20261125_000000_abcd\n"
STOP_ROOT = "/opt/hermes-agent"  # Hermes' install folder as `hermes_root` names it; never read


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    """make(*runs, **settings): the plugin loaded with its agent on, `command` naming a FakeCLI,
    the clock its titles read fixed at NOW; `code(**fields)` builds a code job"""
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    made = []

    def make(*runs, **settings):
        fake = FakeCLI(tmp_path, f"hermes{len(made)}", *runs, show_env=("NOVA_TEST_VISIBLE",))
        made.append(fake)
        # a stop helper is found, so code jobs are served; never started here but at a limit
        stop_found = {"helper_python": str(tmp_path / "no-python"), "hermes_root": STOP_ROOT}
        entry = {"command": str(fake.bin), "agent": True, **stop_found, **settings}
        data = tmp_path / f"data{len(made)}"
        plugin = load_plugin(FOLDER, config=entry, data_dir=data)
        ctx = FakeContext.for_plugin(FOLDER, config=entry, data_dir=data)
        module = sys.modules["nova_plugins.hermes.helper"]
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: NOW))
        workdir = tmp_path / f"work{len(made)}"
        workdir.mkdir()

        def code(**fields):
            (job,) = ctx.agent_jobs(TASK)
            given = {"purpose": "code", "prompt": PROMPT_MARK, "workdir": str(workdir)}
            return dataclasses.replace(job, **given | fields)

        agent = plugin.providers["agent"](ctx)
        return SimpleNamespace(fake=fake, agent=agent, ctx=ctx, data=data, code=code, work=workdir)

    yield make
    for fake in made:
        fake.kill_leftovers()


def answers(text="Done.", session_id=""):
    return run(stdout=hermes_stream(text, session_id=session_id))


def go(h, *jobs):
    """each job run in turn, each logged as a code job"""

    async def all_of():
        return [await h.agent.run(job) for job in jobs]

    results = asyncio.run(all_of())
    logged = (h.data / "code_tasks.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(logged) == len(jobs)
    return results


def head(bin_path):
    return [str(bin_path), "chat", "--query-file", "-", "--format", "stream-json", "--source"]


TITLE = f"{DEFAULT_ASSISTANT_NAME}: {TASK} (c1, {MINUTE})"


@pytest.mark.parametrize("mode", ["tracked", "hidden"])
@pytest.mark.parametrize("tier", ["default", "strong"])
def test_code_job_argv_rows(hermes, mode, tier):
    h = hermes(
        answers(),
        session_improve=mode,
        improve_model=DEFAULT_MODEL,
        improve_model_strong=STRONG_MODEL,
    )
    go(h, h.code(tier=tier))
    (r,) = h.fake.ran(1)
    session = ["cli", "-c", TITLE, "--create-if-missing"] if mode == "tracked" else ["tool"]
    model = STRONG_MODEL if tier == "strong" else DEFAULT_MODEL
    tail = ["--max-turns", "60", "-t", "terminal,file,web", "--provider", "anthropic"]
    assert r["argv"] == [*head(h.fake.bin), *session, *tail, "-m", model]


@pytest.mark.parametrize("tier", ["default", "strong"])
def test_code_job_without_a_model_or_provider_leaves_them_to_hermes(hermes, tier):
    h = hermes(
        answers(),
        session_improve="hidden",
        provider="",
        improve_toolsets="file",
        improve_max_turns=7,
    )
    go(h, h.code(tier=tier))
    (r,) = h.fake.ran(1)
    assert r["argv"] == [*head(h.fake.bin), "tool", "--max-turns", "7", "-t", "file"]


def test_code_job_runs_in_workdir_and_sends_only_the_prompt(hermes):
    h = hermes(answers())
    job = h.code()
    assert job.instructions and job.instructions not in PROMPT_MARK
    go(h, job)
    (r,) = h.fake.ran(1)
    assert r["stdin"] == PROMPT_MARK
    assert r["cwd"] == str(h.work)


def test_code_job_env_is_scrubbed(hermes, monkeypatch):
    for name in DROPS.values():
        monkeypatch.setenv(name, "marker")
    monkeypatch.setenv("NOVA_TEST_VISIBLE", "yes")
    h = hermes(answers())
    go(h, h.code())
    (r,) = h.fake.ran(1)
    leaked = {kind: name for kind, name in DROPS.items() if name in r["env"]}
    assert leaked == {}
    assert r["values"] == {"NOVA_TEST_VISIBLE": "yes"}  # the rest of the environment is kept


def test_code_job_answer_is_not_cut(hermes):
    whole = "x" * 5990 + "\nSORT: repo"
    h = hermes(answers(whole))
    assert go(h, h.code()) == [{"answer": whole}]


@pytest.mark.parametrize(
    "job_limit, budget, given",
    [(120.0, 300.0, 120.0), (0.0, 300.0, 600.0), (99_999.0, 300.0, 3600), (0.0, 1800.0, 3600)],
)
def test_code_job_limit_is_the_jobs_else_the_providers(
    hermes, monkeypatch, job_limit, budget, given
):
    h = hermes(answers(), agent_budget_s=budget)
    launch = sys.modules["nova_plugins.hermes.launch"]
    limits = []
    real = launch.run_job

    async def spy(args, prompt, limit_s, **kw):
        limits.append(limit_s)
        return await real(args, prompt, limit_s, **kw)

    monkeypatch.setattr(launch, "run_job", spy)
    go(h, h.code(limit_s=job_limit))
    assert limits == [given]
    assert given <= slots.TASK_LIMIT_MAX_S


def test_code_job_past_its_limit_says_timed_out(hermes):
    h = hermes(run(stdout=hermes_stream("late"), hold=True))
    assert go(h, h.code(limit_s=1.0)) == [{"error": "timed out"}]


def test_code_job_never_escalates_or_resumes(hermes):
    """a cheap model's ESCALATE line is the answer, a failure is not run again, and a later job
    of the same conversation starts a new session"""
    escalate = "ESCALATE: this needs a bigger model"
    h = hermes(
        answers(escalate, session_id="h-1"), run(stderr="boom", exit=1), session_improve="hidden"
    )
    first, second = h.code(), h.code()
    assert first.conversation_key == second.conversation_key
    assert go(h, first, second) == [{"answer": escalate}, {"error": "failed"}]
    runs = h.fake.ran(2)
    assert all("--resume" not in r["argv"] for r in runs)
    assert all(r["argv"][r["argv"].index("--max-turns") + 1] == "60" for r in runs)


def test_code_job_session_id_reaches_found_session(hermes):
    h = hermes(answers(session_id=FINAL))
    go(h, h.code())
    assert h.ctx.sessions == [FINAL]


def test_code_job_whose_title_is_taken_runs_once_more_hidden(hermes):
    clash = run(stderr=CLASH.format(title=TITLE), exit=1)
    h = hermes(clash, answers("Done."))
    assert go(h, h.code()) == [{"answer": "Done."}]
    tracked, hidden = h.fake.ran(2)
    assert "-c" in tracked["argv"] and "-c" not in hidden["argv"]
    assert hidden["argv"][hidden["argv"].index("--source") + 1] == "tool"


def test_a_private_askers_code_job_is_hidden(hermes):
    h = hermes(answers(session_id=FINAL))
    go(h, h.code(asker_private=True))
    (r,) = h.fake.ran(1)
    assert "-c" not in r["argv"]


RECORD = ["task_id", "tier", "model", "t_start", "elapsed_s", "outcome"]


def test_code_log_has_no_prompt_or_folder(hermes):
    h = hermes(answers(), run(stderr="boom", exit=1), improve_model_strong=STRONG_MODEL)
    go(h, h.code(tier="strong"), h.code())
    text = (h.data / "code_tasks.jsonl").read_text(encoding="utf-8")
    recs = [json.loads(x) for x in text.splitlines()]
    assert [list(rec) for rec in recs] == [RECORD, RECORD]
    picked = [(r["task_id"], r["tier"], r["model"], r["outcome"]) for r in recs]
    assert picked == [("c1", "strong", STRONG_MODEL, "answer"), ("c1", "default", "", "error")]
    assert all(type(r["t_start"]) is float and type(r["elapsed_s"]) is float for r in recs)
    assert PROMPT_MARK not in text and str(h.work) not in text and TASK not in text
    assert not (h.data / "claude_tasks.jsonl").exists()


@pytest.mark.parametrize("tier", ["zz-tier", "", "Strong", pytest.param("x" * 5000, id="long")])
def test_a_code_job_of_an_unknown_tier_is_refused_and_starts_nothing(hermes, tier):
    h = hermes(answers(), improve_model=DEFAULT_MODEL, improve_model_strong=STRONG_MODEL)
    assert go(h, h.code(tier=tier)) == [{"error": "failed"}]
    assert h.fake.runs() == []
    (rec,) = [json.loads(x) for x in (h.data / "code_tasks.jsonl").read_text().splitlines()]
    assert list(rec) == RECORD
    # the caller's text is not kept: a fixed-shape record holds no text of any length
    assert (rec["tier"], rec["model"], rec["outcome"]) == ("", "", "error")


@pytest.mark.parametrize("stop_on_cancel", [True, False])
def test_without_a_stop_helper_hermes_serves_answers_only(hermes, stop_on_cancel):
    """a code job that could not be stopped is not taken: a cancel would leave it editing files"""
    unfound = {"helper_python": "", "hermes_root": "", "stop_on_cancel": stop_on_cancel}
    h = hermes(answers(), **unfound)
    kept, reason = slots.read("agent", h.agent)
    assert (reason, kept.purposes) == ("", ("answer",))
    assert asyncio.run(h.agent.run(h.code())) == {"error": "unsupported"}
    assert h.fake.runs() == []
    assert not (h.data / "code_tasks.jsonl").exists()


def test_hermes_serves_answers_and_code(hermes):
    h = hermes(answers())
    kept, reason = slots.read("agent", h.agent)
    assert (reason, kept.purposes) == ("", ("answer", "code"))


TURNS_REASON = "`improve_max_turns` must be a whole number from 1 to 200"


@pytest.mark.parametrize("value", [0, 201, -37, 7777])
def test_improve_max_turns_check_names_key_not_value(fake_hermes, body, value):
    config = {"command": str(fake_hermes(body.answers("x"))), "improve_max_turns": value}
    with pytest.raises(PluginError) as error:
        load_plugin(FOLDER, config=config)
    reason = str(error.value)
    assert reason.endswith(TURNS_REASON)
    assert str(value) not in reason.removesuffix(TURNS_REASON)


@pytest.mark.parametrize("value", [1, 200])
def test_improve_max_turns_ends_load(fake_hermes, body, value):
    config = {"command": str(fake_hermes(body.answers("x"))), "improve_max_turns": value}
    load_plugin(FOLDER, config=config)

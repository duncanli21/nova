"""Which Hermes session each kind of job runs in: `sessions.profile`, from the `session_<kind>`
settings. `tracked` files it with the owner's own sessions under a title; `hidden` starts Hermes as
before. Every child is a plugin_api.testing.FakeCLI named by the `command` setting, so the refusing
stand-in on PATH and the real `hermes` are never run."""

import asyncio
import dataclasses
import json
import logging
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api import FrontierJob, PluginError, slots
from speakrail.plugin_api.testing import (
    DEFAULT_ASSISTANT_NAME,
    FakeCLI,
    FakeContext,
    load_plugin,
    run,
)

from .conftest import hermes_stream

FOLDER = Path(__file__).resolve().parent.parent
ROOT = FOLDER.parents[1]

KINDS = ("helper", "handoff", "frontier")
NOW = 1_764_000_000.0  # a fixed moment for the titles
MINUTE = time.strftime("%Y-%m-%d %H:%M", time.localtime(NOW))
NAME = DEFAULT_ASSISTANT_NAME
# each kind's job here: its label and id as its title shows them
LABELS = {
    "helper": ("background text job", "h1"),
    "handoff": ("check the disk", "c1"),
    "frontier": ("is a pension worth it", "f1"),
}
CLASH = "Title '{title}' is already in use by session 20261125_000000_abcd\n"
MARKER = "zq-not-a-mode-41"
PRIVACY = (
    "With `session_handoff` or `session_frontier` set to `tracked` (the default), the task, its "
    "context and the last 30 lines of what was said are kept as normal Hermes sessions: listed "
    "with your own sessions, searchable by your later Hermes agents, and kept until you delete "
    "them. Set `hidden` to keep them out of your lists."
)
CLAUSE = "keeps hand-offs as Hermes sessions"


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    """make(*runs, **settings): the plugin loaded with its agent and frontier on, `command`
    naming a FakeCLI, and the clock its titles read fixed at NOW"""
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))  # the frontier starts its child in ~
    made = []

    def make(*runs, **settings):
        fake = FakeCLI(tmp_path, f"hermes{len(made)}", *runs)
        made.append(fake)
        entry = {"command": str(fake.bin), "agent": True, "frontier": True, **settings}
        data = tmp_path / f"data{len(made)}"  # each its own log files
        plugin = load_plugin(FOLDER, config=entry, data_dir=data)
        ctx = FakeContext.for_plugin(FOLDER, config=entry, data_dir=data)
        module = sys.modules["nova_plugins.hermes.helper"]
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: NOW))
        return SimpleNamespace(fake=fake, plugin=plugin, ctx=ctx, data=data)

    yield make
    for fake in made:
        fake.kill_leftovers()


def launch_module():
    return sys.modules["nova_plugins.hermes.launch"]


def sessions_module():
    return sys.modules["nova_plugins.hermes.sessions"]


def question(ctx, n=1, **asker):
    """the question core builds for a page with the access key (pass `asker_private` to say
    otherwise), showing and finding into `ctx` as its agent_jobs do"""
    label, _ = LABELS["frontier"]
    return FrontierJob(
        question=label,
        context="",
        depth="quick",
        conversation="",
        prompt=f"Question: {label}",
        session_id="session-7",
        label=label,
        task_id=f"f{n}",
        show=ctx.shown.append,
        found_session=ctx.sessions.append,
        **({"asker_private": False} | asker),
    )


def ask(h, kind, *tasks):
    """one job of `kind` (a hand-off per task) through the provider the plugin built"""
    provided = h.plugin.providers[{"handoff": "agent"}.get(kind, kind)](h.ctx)

    async def go():
        if kind == "helper":
            return [await provided.ask("Summarise: the tea was cold.", 10)]
        if kind == "frontier":
            return [await provided.ask(question(h.ctx))]
        return [await provided.run(job) for job in h.ctx.agent_jobs(*tasks or ["check the disk"])]

    return asyncio.run(go())


def title(kind, suffix=""):
    label, task_id = LABELS[kind]
    return f"{NAME}: {label} ({task_id}{suffix}, {MINUTE})"


def tracked(argv, title_text):
    """argv as a hidden run's, the session flags put back as a tracked run has them"""
    at = argv.index("--source")
    return [*argv[:at], "--source", "tool", *argv[at + 5 :]], argv[at : at + 5] == [
        "--source",
        "cli",
        "-c",
        title_text,
        "--create-if-missing",
    ]


ANSWERS = {
    "helper": hermes_stream("A summary."),
    "handoff": hermes_stream("The disk is fine.", session_id="h-1"),
    "frontier": hermes_stream("Yes.\nConfidence: high", session_id="h-2"),
}


# ------------------------------------------------------------------ the six cases
@pytest.mark.parametrize("kind", KINDS)
def test_each_kind_tracked_or_hidden_gives_its_argv(hermes, kind):
    hidden = hermes(run(stdout=ANSWERS[kind]), **{f"session_{kind}": "hidden"})
    ask(hidden, kind)
    (before,) = hidden.fake.ran(1)
    on = hermes(run(stdout=ANSWERS[kind]), **{f"session_{kind}": "tracked"})
    ask(on, kind)
    (after,) = on.fake.ran(1)
    at = before["argv"].index("--source")
    assert before["argv"][at : at + 2] == ["--source", "tool"] and "-c" not in before["argv"]
    as_hidden, flags_ok = tracked(after["argv"], title(kind))
    assert flags_ok, after["argv"]
    assert as_hidden[1:] == before["argv"][1:]  # the rest is the same, byte for byte


def test_with_the_defaults_handoff_and_frontier_are_tracked_and_the_helper_hidden(hermes):
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    defaults = {k: v for k, v in manifest.items() if k.startswith("session_")}
    assert defaults == {
        "session_handoff": "tracked",
        "session_frontier": "tracked",
        "session_improve": "tracked",
        "session_helper": "hidden",
        "session_title_prefix": "{name}: ",
    }
    argvs = {}
    for kind in KINDS:
        h = hermes(run(stdout=ANSWERS[kind]))
        ask(h, kind)
        (r,) = h.fake.ran(1)
        argvs[kind] = r["argv"]
    for kind in ("handoff", "frontier"):
        assert tracked(argvs[kind], title(kind))[1], argvs[kind]
    helper = argvs["helper"]
    assert helper[helper.index("--source") + 1] == "tool" and "-c" not in helper


def test_two_handoffs_with_the_same_label_get_different_titles(hermes):
    h = hermes(run(stdout=hermes_stream("Fine.", session_id="")))  # nothing to resume
    ask(h, "handoff", "check the disk", "check the disk")
    titles = [r["argv"][r["argv"].index("-c") + 1] for r in h.fake.ran(2)]
    assert titles == [title("handoff"), title("handoff").replace("(c1,", "(c2,")]


def test_an_escalated_run_is_a_fresh_session_with_a_title_of_its_own(hermes):
    h = hermes(run(stdout=hermes_stream("ESCALATE: too big")), run(stdout=ANSWERS["handoff"]))
    ask(h, "handoff")
    titles = [r["argv"][r["argv"].index("-c") + 1] for r in h.fake.ran(2)]
    assert titles == [title("handoff"), title("handoff", ", sonnet")]


@pytest.mark.parametrize("kind", KINDS)
def test_a_title_hermes_refuses_gives_exactly_one_hidden_retry(hermes, kind, caplog):
    caplog.set_level(logging.DEBUG)
    taken = run(stderr=CLASH.format(title=title(kind)), exit=1)
    h = hermes(taken, run(stdout=ANSWERS[kind]), **{f"session_{kind}": "tracked"})
    answered = ask(h, kind)
    first, second = h.fake.ran(2)
    assert tracked(first["argv"], title(kind))[1]
    at = second["argv"].index("--source")
    assert second["argv"][at : at + 2] == ["--source", "tool"] and "-c" not in second["argv"]
    assert answered[0] not in (None, {}) and "error" not in str(answered[0])
    said = [r.getMessage() for r in caplog.records if "title was taken" in r.getMessage()]
    assert said == [f"a tracked {kind} session's title was taken; the job runs once more, hidden"]
    assert title(kind) not in caplog.text


@pytest.mark.parametrize("kind", KINDS)
def test_a_refused_titles_session_is_never_shown(hermes, kind):
    """Hermes names the session, then refuses its title: the job runs hidden and shows none"""
    said = f"Session: {EARLY}\n" + CLASH.format(title=title(kind))
    tracked = {f"session_{kind}": "tracked"}
    h = hermes(run(stderr=said, exit=1), run(stdout=ANSWERS[kind]), **tracked)
    ask(h, kind)
    h.fake.ran(2)
    assert h.ctx.sessions == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "failed",
    [
        run(stderr="a note: Title 'x' is already in use by session y\n", exit=1),
        run(
            stdout=hermes_stream("half done", exit_code=1),
            stderr=CLASH.format(title="anything"),
            exit=1,
        ),
    ],
    ids=["phrase-inside-a-line", "after-a-turn"],
)
def test_an_ordinary_tracked_failure_runs_once(hermes, kind, failed):
    """only Hermes' own refusal, a line of its own before any turn, is a taken title: a run that
    did turns and failed is not run again"""
    settings = {f"session_{kind}": "tracked", "agent_model": "claude-sonnet-5-5"}  # no escalation
    h = hermes(failed, run(stdout=ANSWERS[kind]), **settings)
    ask(h, kind)
    h.fake.ran(1)


@pytest.mark.parametrize("kind", KINDS)
def test_a_retry_that_fails_again_is_not_retried(hermes, kind):
    settings = {f"session_{kind}": "tracked", "agent_model": "claude-sonnet-5-5"}  # no escalation
    h = hermes(run(stderr=CLASH.format(title=title(kind)), exit=1), **settings)
    ask(h, kind)
    h.fake.ran(2)


def test_a_tracked_follow_up_resumes_as_cli_without_a_title_and_the_session_is_let_go_after(
    hermes,
):
    """three follow-ups in one conversation: the first makes the titled session, the second
    and third resume it (each let it go when it ended, so the next may take it)"""
    h = hermes(run(stdout=ANSWERS["handoff"]), session_handoff="tracked")
    ask(h, "handoff", "check the disk", "check it again", "and once more")
    made, *resumed = (r["argv"] for r in h.fake.ran(3))
    assert tracked(made, title("handoff"))[1], made
    for argv in resumed:
        at = argv.index("--source")
        assert argv[at : at + 2] == ["--source", "cli"] and "-c" not in argv, argv
        assert argv[-2:] == ["--resume", "h-1"] and "--create-if-missing" not in argv, argv


def test_a_refused_resume_then_a_taken_title_is_three_starts_and_never_a_fourth(hermes):
    """each of the job's three starts was refused before any turn: the third, hidden, answers"""
    settings = {"session_handoff": "tracked", "agent_model": "claude-sonnet-5-5"}
    h = hermes(
        says("handoff", stdout_id=FINAL),
        run(stderr="refused\n", exit=2),
        run(stderr=CLASH.format(title="taken"), exit=1),
        run(stdout=ANSWERS["handoff"]),
        **settings,
    )
    first, second = ask(h, "handoff", "check the disk", "check it again")
    _, resumed, titled, hidden = h.fake.ran(4)
    assert resumed["argv"][-2:] == ["--resume", FINAL]
    assert "-c" in titled["argv"] and "--resume" not in titled["argv"]
    assert "-c" not in hidden["argv"] and "--resume" not in hidden["argv"]
    assert "error" not in str(second) and second not in (None, {})


@pytest.mark.parametrize(
    "label,head", [("--help me", "help me"), ("- -x", "x"), ("-", ""), ("a-b", "a-b")]
)
def test_a_title_never_starts_with_a_dash_hermes_would_read_as_a_flag(hermes, label, head):
    hermes(run())
    chosen = sessions_module().profile(
        "handoff",
        label=label,
        task_id="c1",
        now=NOW,
        config={"session_handoff": "tracked", "session_title_prefix": ""},
        assistant_name="Ada",
    )
    assert chosen.title == f"{head} (c1, {MINUTE})"


# ------------------------------------------------------------------ the decision point
@pytest.mark.parametrize("mode", ["tracked", "hidden"])
def test_improve_is_decided_by_profile_like_the_others(hermes, mode):
    hermes(run())
    chosen = sessions_module().profile(
        "improve",
        label="make the timer quieter",
        task_id="i4",
        now=NOW,
        config={"session_improve": mode, "session_title_prefix": "{name}: "},
        assistant_name="Ada",
    )
    expected = {
        "tracked": ("cli", f"Ada: make the timer quieter (i4, {MINUTE})", True),
        "hidden": ("tool", None, False),
    }
    assert tuple(chosen) == expected[mode]
    assert type(chosen).__name__ == "Profile" and sessions_module().TRACKED_SOURCE == "cli"


def test_an_unknown_kind_raises(hermes):
    hermes(run())
    with pytest.raises(ValueError):
        sessions_module().profile(
            "nope", label="x", task_id="c1", now=NOW, config={}, assistant_name="Ada"
        )


def test_a_long_title_shortens_the_label_to_at_most_100_characters(hermes):
    hermes(run())
    sessions = sessions_module()
    settings = {"session_handoff": "tracked", "session_title_prefix": "[{name}] "}
    chosen = sessions.profile(
        "handoff",
        label="find " + "every large file " * 10,
        task_id="c12",
        now=NOW,
        config=settings,
        assistant_name="Ada",
    )
    assert sessions.TITLE_MAX_CHARS == 100 and len(chosen.title) == 100
    assert chosen.title.startswith("[Ada] find every large file")
    assert chosen.title.endswith(f" (c12, {MINUTE})")


def test_only_launch_names_the_session_flags():
    """one decision point: no other `--source` or `-c` anywhere in the plugin"""
    files = sorted(FOLDER.glob("*.py"))
    found = {
        flag: [p.name for p in files for _ in range(p.read_text().count(flag))]
        for flag in ('"--source"', '"-c"')
    }
    assert found == {'"--source"': ["launch.py"], '"-c"': ["launch.py"]}


# ------------------------------------------------------------------ a bad value, and the texts
@pytest.mark.parametrize("kind", [*KINDS, "improve"])
def test_a_bad_session_value_is_refused_naming_the_key_never_the_value(
    hermes, kind, tmp_path, caplog
):
    """`plugin list` with the same value: tests/test_plugin_cli.py"""
    caplog.set_level(logging.DEBUG)
    good = hermes(run())
    entry = {"command": good.ctx.config["command"], f"session_{kind}": MARKER}
    with pytest.raises(PluginError) as refused:
        load_plugin(FOLDER, config=entry, data_dir=tmp_path / "data")
    reason = str(refused.value)
    assert f"session_{kind}" in reason and MARKER not in reason
    assert MARKER not in caplog.text


def test_the_manifest_readme_and_example_say_what_a_tracked_session_keeps():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert CLAUSE in manifest["description"]
    readme = (FOLDER / "README.md").read_text(encoding="utf-8").split("\n\n")
    assert readme[1] == PRIVACY  # the first paragraph after the heading
    example = (ROOT / "config" / "nova.example.toml").read_text(encoding="utf-8")
    keys = ["session_handoff", "session_frontier", "session_improve", "session_helper"]
    assert all(f'# {k} = "' in example for k in keys)
    assert '"tracked" or "hidden"' in example and "until you delete it" in example


# ------------------------------------------------------------------ where the session is (15B)
OPEN_COMMAND = "hermes chat --resume {session}"
RUNNING_THERE = "running: anything you type there waits until it finishes"


@pytest.mark.parametrize("mode", ["tracked", "hidden"])
def test_the_open_command_is_built_from_the_word_hermes_never_from_the_command_setting(
    hermes, mode
):
    """core reads it once, as it reads the rest of the provider; `command` names a fake here"""
    h = hermes(run(), session_handoff=mode, session_frontier=mode)
    assert h.ctx.config["command"] != "hermes"
    for slot in ("agent", "frontier"):
        kept, why = slots.read(slot, h.plugin.providers[slot](h.ctx))
        assert (kept.open_command, why) == (OPEN_COMMAND, "")


def test_the_readme_says_what_typing_into_a_running_jobs_session_does():
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    assert "`hermes chat --resume <session>`" in readme
    assert f'"{RUNNING_THERE}"' in " ".join(readme.split())


EARLY, FINAL = "20261125_140500_ab12cd", "20261125_140501_ef34gh"
JOBS = ("handoff", "frontier")  # a helper job has no task: nothing shows its session
ANSWER_TEXT = {"handoff": "The disk is fine.", "frontier": "Yes.\nConfidence: high"}
LOG_FILE = {"handoff": "claude_tasks.jsonl", "frontier": "frontier_tasks.jsonl"}


def says(kind, *, stdout_id="", stderr=""):
    """a run answering as Hermes does: `stdout_id` in its result event, `stderr` as given"""
    return run(stdout=hermes_stream(ANSWER_TEXT[kind], session_id=stdout_id), stderr=stderr)


def records(h, kind):
    """the job's log records, without the times that differ from run to run"""
    lines = (h.data / LOG_FILE[kind]).read_text(encoding="utf-8").splitlines()
    return [{k: v for k, v in json.loads(x).items() if k not in TIMES} for x in lines]


TIMES = ("t_start", "elapsed_s")


@pytest.mark.parametrize("kind", JOBS)
@pytest.mark.parametrize("mode", ["tracked", "hidden"])
def test_the_session_is_found_only_for_a_tracked_job(hermes, kind, mode):
    said = f"Session: {EARLY}\n"
    h = hermes(says(kind, stdout_id=EARLY, stderr=said), **{f"session_{kind}": mode})
    ask(h, kind)
    assert h.ctx.sessions == ([EARLY] if mode == "tracked" else [])


@pytest.mark.parametrize("kind", JOBS)
@pytest.mark.parametrize(
    "where",
    ["stderr only", "stdout only", "both, differing"],
)
def test_the_session_comes_from_stderr_at_once_and_the_result_wins_at_the_end(
    hermes, kind, where, caplog
):
    caplog.set_level(logging.DEBUG)
    given = {
        "stderr only": {"stderr": f"Session: {EARLY}\n"},
        "stdout only": {"stdout_id": FINAL},
        "both, differing": {
            "stderr": f"Session: {EARLY}\nsession_id: {FINAL}\n",
            "stdout_id": FINAL,
        },
    }[where]
    h = hermes(says(kind, **given))
    ask(h, kind)
    found = {"stderr only": [EARLY], "stdout only": [FINAL], "both, differing": [EARLY, FINAL]}
    assert h.ctx.sessions == found[where]
    differed = [r.getMessage() for r in caplog.records if "differed" in r.getMessage()]
    assert differed == (
        ["the session Hermes named at the start and at the end differed; the end's"]
        if where == "both, differing"
        else []
    )
    assert EARLY not in caplog.text and FINAL not in caplog.text


@pytest.mark.parametrize("kind", JOBS)
def test_with_no_session_named_a_tracked_job_is_as_a_job_that_captures_nothing(hermes, kind):
    """the same result, the same shown text and the same log record as with capture off"""
    seen = []
    for mode in ("tracked", "hidden"):
        h = hermes(says(kind), **{f"session_{kind}": mode})
        answered = ask(h, kind)
        seen.append((answered, h.ctx.shown, h.ctx.sessions, records(h, kind)))
    assert seen[0] == seen[1] and seen[0][2] == []


@pytest.mark.parametrize("kind", JOBS)
@pytest.mark.parametrize("bad", ["../../etc", "a b", "-flag", "x" * 129, "s;rm"])
def test_a_session_that_is_not_a_session_ref_is_dropped_and_logged_once(hermes, kind, bad, caplog):
    caplog.set_level(logging.DEBUG)
    h = hermes(says(kind, stdout_id=bad, stderr=f"Session: {bad}\n"))
    ask(h, kind)
    assert h.ctx.sessions == []
    dropped = [r.getMessage() for r in caplog.records if "not a session id" in r.getMessage()]
    assert dropped == ["Hermes named a session that is not a session id; it is not shown"]
    assert bad not in caplog.text


def test_the_handoff_log_record_keeps_the_result_session(hermes):
    h = hermes(says("handoff", stdout_id=FINAL, stderr=f"Session: {EARLY}\n"))
    ask(h, "handoff")
    (rec,) = records(h, "handoff")
    assert rec["session_id"] == FINAL


@pytest.mark.parametrize("kind", JOBS)
def test_a_failures_detail_leaves_out_the_lines_that_name_the_session(hermes, kind):
    said = f"Session: {EARLY}\nprovider refused the key\nsession_id: {EARLY}\n"
    failing = run(stdout=hermes_stream("", session_id=EARLY, exit_code=1), stderr=said, exit=1)
    settings = {"agent_model": "claude-sonnet-5-5"}  # no escalation: one run
    h = hermes(failing, **settings)
    ask(h, kind)
    (rec,) = records(h, kind)
    assert "provider refused the key" in rec["error_detail"]
    assert "Session:" not in rec["error_detail"] and "session_id:" not in rec["error_detail"]


def test_the_session_is_found_while_the_handoff_still_runs(hermes, fake_hermes, tmp_path):
    """the fake waits for `found` to be called before it answers: found only at the end, it
    would wait past the run's limit"""
    hermes(run())
    launch, gate = launch_module(), tmp_path / "found"
    body = (
        "import time\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init'}), flush=True)\n"
        f"sys.stderr.write('Session: {EARLY}\\n'); sys.stderr.flush()\n"
        f"gate, t0 = {str(gate)!r}, time.monotonic()\n"
        "while not os.path.exists(gate) and time.monotonic() - t0 < 20: time.sleep(0.02)\n"
        "print(json.dumps({'type': 'result', 'exit_code': 0, 'text': 'ok', 'session_id': ''}))\n"
    )
    script, found = str(fake_hermes(body)), []

    def told(session_id):
        found.append(session_id)
        gate.touch()

    def args(session):
        return launch.argv(script, session=session, toolsets="todo", max_turns=1)

    sessions = sessions_module()
    tracked = sessions.Profile(sessions.TRACKED_SOURCE, title("handoff"), True)
    places = {"env": {}, "cwd": None, "found": told}
    result = asyncio.run(launch.run_session("handoff", tracked, args, "p", 10, **places))
    assert (result.text, found) == ("ok", [EARLY])


# ------------------------------------------------------------------ a private asker's question
def unsaid(job):
    """the same job built without saying who asked"""
    fields = dataclasses.fields(job)
    return FrontierJob(
        **{f.name: getattr(job, f.name) for f in fields if f.name != "asker_private"}
    )


@pytest.mark.parametrize("asker", ["private", "unsaid"])
@pytest.mark.parametrize("mode", ["tracked", "hidden"])
def test_a_private_askers_question_is_hidden_and_finds_no_session_whatever_the_setting(
    hermes, mode, asker
):
    """core marks a question from a page without the access key or an API client
    `asker_private`; a job built without saying counts as one"""
    said = f"Session: {EARLY}\nsession_id: {FINAL}\n"
    h = hermes(says("frontier", stdout_id=FINAL, stderr=said), session_frontier=mode)
    job = question(h.ctx, asker_private=True)
    job = unsaid(job) if asker == "unsaid" else job
    provided = h.plugin.providers["frontier"](h.ctx)
    answered = asyncio.run(provided.ask(job))
    (r,) = h.fake.ran(1)
    at = r["argv"].index("--source")
    assert r["argv"][at : at + 2] == ["--source", "tool"] and "-c" not in r["argv"]
    assert h.ctx.sessions == []
    assert list(answered.items()) == [("answer", "Yes."), ("confidence", "high")]
    (rec,) = records(h, "frontier")
    assert EARLY not in json.dumps(rec) and FINAL not in json.dumps(rec)


def unsaid_handoff(job):
    """the same hand-off built without saying who asked"""
    fields = dataclasses.fields(job)
    return type(job)(**{f.name: getattr(job, f.name) for f in fields if f.name != "asker_private"})


@pytest.mark.parametrize("asker", ["private", "unsaid"])
@pytest.mark.parametrize("mode", ["tracked", "hidden"])
def test_a_private_askers_handoff_is_hidden_and_finds_no_session_whatever_the_setting(
    hermes, mode, asker
):
    """as a question: core marks a hand-off from a session that takes over no tasks
    `asker_private` and gives it no found_session; a job built without saying (a keyed page's
    found_session kept) counts as one; its escalated run is hidden too"""
    said = f"Session: {EARLY}\nsession_id: {FINAL}\n"
    escalates = run(stdout=hermes_stream("ESCALATE: too big"), stderr=said)
    h = hermes(escalates, says("handoff", stdout_id=FINAL, stderr=said), session_handoff=mode)
    if asker == "unsaid":
        (job,) = map(unsaid_handoff, h.ctx.agent_jobs("check the disk"))
    else:
        (job,) = h.ctx.agent_jobs("check the disk", asker_private=True)
    assert job.asker_private is True
    answered = asyncio.run(h.plugin.providers["agent"](h.ctx).run(job))
    for r in h.fake.ran(2):
        at = r["argv"].index("--source")
        assert r["argv"][at : at + 2] == ["--source", "tool"] and "-c" not in r["argv"]
    assert h.ctx.sessions == []
    assert answered == {"answer": "The disk is fine."}


def test_a_handoff_core_builds_for_a_keyed_page_says_so_and_is_tracked(hermes):
    h = hermes(says("handoff", stdout_id=FINAL), session_handoff="tracked")
    (job,) = h.ctx.agent_jobs("check the disk")
    assert job.asker_private is False
    asyncio.run(h.plugin.providers["agent"](h.ctx).run(job))
    (r,) = h.fake.ran(1)
    assert tracked(r["argv"], title("handoff"))[1]
    assert h.ctx.sessions == [FINAL]


def test_profile_makes_a_private_askers_job_hidden_whatever_the_setting(hermes):
    hermes(run())
    settings = {"session_frontier": "tracked", "session_title_prefix": "{name}: "}
    chosen = {
        private: sessions_module().profile(
            "frontier",
            label="is a pension worth it",
            task_id="f1",
            now=NOW,
            config=settings,
            assistant_name="Ada",
            private=private,
        )
        for private in (True, False)
    }
    assert tuple(chosen[True]) == ("tool", None, False)
    assert tuple(chosen[False])[::2] == ("cli", True)

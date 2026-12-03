"""Self-sorting: the three lines the worker's report ends with, parsed by the gate into the job's
`sort`, kept in issue.json and result.json, never spoken and never in a tool's result; and the
installed jobs sorted `repo` listed by the `proposals` command."""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from speakrail.plugin_api import leaks
from speakrail.plugin_api.testing import FakeContext, call_tool

# the plugin's modules, set for each test by conftest.py (MODULES)
C = G = J = W = SV = MS = None

FOLDER = Path(__file__).resolve().parent.parent
NOT_SORTED = {"scope": "personal", "kind": "feature", "reason": "not sorted"}
FOOTER = "scope: repo\nkind: bug\nreason: the timer said seconds as minutes"
REPO_BUG = {"scope": "repo", "kind": "bug", "reason": "the timer said seconds as minutes"}
REPORT = "The timer read seconds as minutes. I fixed the unit and added a test."
# what the gate answers for a code fix that passed
READY = {"status": "ready", "diff_stat": " 1 file changed", "commit": "c0ffee", "checks": {}}


def _sh(*a, cwd):
    subprocess.run(
        a,
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    )


@pytest.fixture
def run(app, monkeypatch):
    """run(report, gate_result) -> what was delivered, as (voice result, phone text): one job run
    by run_job with the worker's final report `report` and the gate's answer `gate_result`"""
    r = app.core.repo_root  # the app fixture's checkout: a repo on `live`, given a first commit
    (r / "a.py").write_text("x = 1\n")
    _sh("git", "add", "-A", cwd=r)
    _sh("git", "commit", "-qm", "base", cwd=r)
    delivered = []

    async def deliver(svc, res, phone_text=None):
        delivered.append((res, phone_text))

    def go(report: str, gate_result: dict = READY, jid: str = "j1"):
        async def worker(job, wt, prompt_file, model):
            return {
                "rc": 0,
                "timed_out": False,
                "text": report,
                "model": model,
                "elapsed_s": 0,
                "result_event": {},
                "error": "",
            }

        async def gate(job, wt):
            return json.loads(json.dumps(gate_result))

        monkeypatch.setattr(W, "deliver", deliver)
        monkeypatch.setattr(W, "_run_worker", worker)
        monkeypatch.setattr(W, "gate", gate)
        J.save(
            {
                "id": jid,
                "status": "queued",
                "issue": "the timer says the wrong unit",
                "created": 1,
                "updated": 1,
                "attempt": 1,
            }
        )
        delivered.clear()
        asyncio.run(W.run_job(jid))
        return list(delivered)

    return go


def _result(jid: str) -> dict:
    return json.loads(Path(J.jdir(jid), "result.json").read_text())


# ---------------------------------------------------------------- parse_sort
@pytest.mark.parametrize(
    "text,sort,rest",
    [
        # at the end, blank lines around them
        (REPORT + "\n\n" + FOOTER + "\n\n", REPO_BUG, REPORT),
        (
            REPORT + "\nscope: personal\nkind: feature\nreason: x\n",
            {"scope": "personal", "kind": "feature", "reason": "x"},
            REPORT,
        ),
        (FOOTER, REPO_BUG, ""),
        # none at all: the text is unchanged
        (REPORT, NOT_SORTED, REPORT),
        (REPORT + "\n", NOT_SORTED, REPORT + "\n"),
        ("", NOT_SORTED, ""),
        # out of order
        (REPORT + "\nkind: bug\nscope: repo\nreason: x", NOT_SORTED, REPORT),
        # an unknown word
        (REPORT + "\nscope: everyone\nkind: bug\nreason: x", NOT_SORTED, REPORT),
        (REPORT + "\nscope: repo\nkind: chore\nreason: x", NOT_SORTED, REPORT),
        # in the middle
        (FOOTER + "\n" + REPORT, NOT_SORTED, REPORT),
        # two of the three, an empty reason, a line between them, another case
        (REPORT + "\nscope: repo\nkind: bug", NOT_SORTED, REPORT),
        (REPORT + "\nscope: repo\nkind: bug\nreason: ", NOT_SORTED, REPORT),
        (REPORT + "\nscope: repo\nkind: bug\nalso\nreason: x", NOT_SORTED, REPORT + "\nalso"),
        (REPORT + "\nScope: repo\nKind: bug\nReason: x", NOT_SORTED, REPORT),
        # more after the word
        (REPORT + "\nscope: repo please\nkind: bug\nreason: x", NOT_SORTED, REPORT),
        # dressed up: not sorted, and still never spoken
        (REPORT + "\n`scope: repo`\n`kind: bug`\n`reason: x`", NOT_SORTED, REPORT),
        (REPORT + "\n- scope: repo\n- kind: bug\n- reason: x", NOT_SORTED, REPORT),
        (REPORT + "\n**scope:** repo\n**kind:** bug\n**reason:** x", NOT_SORTED, REPORT),
        (REPORT + "\nscope： repo\nkind： bug\nreason： x", NOT_SORTED, REPORT),
        (REPORT + "\n> _Scope_ : repo", NOT_SORTED, REPORT),
        # a reason with no word in it
        (REPORT + "\nscope: repo\nkind: bug\nreason: ...", NOT_SORTED, REPORT),
        (REPORT + "\nscope: repo\nkind: bug\nreason: - .", NOT_SORTED, REPORT),
        # only lines that look like sort lines: nothing is left to say
        ("Reason: x\nreason: y", NOT_SORTED, ""),
        # words that only start like one
        (
            REPORT + "\nKind regards: the agent\nReasonable: yes",
            NOT_SORTED,
            REPORT + "\nKind regards: the agent\nReasonable: yes",
        ),
    ],
)
def test_parse_sort(text, sort, rest):
    assert G.parse_sort(text, persona_only=False) == (sort, rest)


def test_the_reason_is_cut_to_200_characters():
    sort, rest = G.parse_sort(
        REPORT + "\nscope: repo\nkind: bug\nreason: " + "a" * 300, persona_only=False
    )
    assert sort == {"scope": "repo", "kind": "bug", "reason": "a" * 200} and rest == REPORT


def test_parse_sort_gives_a_fresh_dict_each_time():
    G.parse_sort(REPORT, persona_only=False)[0]["scope"] = "repo"
    assert G.parse_sort(REPORT, persona_only=False)[0] == NOT_SORTED


@pytest.mark.parametrize(
    "report,sort",
    [
        (REPORT + "\n" + FOOTER, REPO_BUG),
        (REPORT, NOT_SORTED),
        (REPORT + "\nkind: bug\nscope: repo\nreason: x", NOT_SORTED),
        (REPORT + "\nscope: everyone\nkind: bug\nreason: x", NOT_SORTED),
        (FOOTER + "\n" + REPORT, NOT_SORTED),
        (REPORT + "\n`scope: repo`\n`kind: bug`\n`reason: x`", NOT_SORTED),
        (REPORT + "\n- scope: repo\n- kind: bug\n- reason: x", NOT_SORTED),
    ],
)
@pytest.mark.parametrize("gate_result", [READY, {**READY, "status": "failed", "reason": "no"}])
def test_sort_lines_parsed_only_at_the_end_and_never_spoken(run, report, sort, gate_result):
    [(voice, phone)] = run(report, gate_result)
    assert J.load("j1")["sort"] == sort
    spoken = json.dumps(voice) + phone
    assert REPORT in spoken
    for word in ("scope", "kind:", "reason:", "everyone"):
        assert word not in spoken and word not in _result("j1")["summary"]


def _worker_run(run, monkeypatch, out: dict, jid: str = "j2"):
    """one job run whose worker answers `out` (the checkout set up by a first run)"""

    async def worker(job, wt, prompt_file, model):
        return {"model": model, "elapsed_s": 0, "result_event": {}, **out}

    run(REPORT + "\n" + FOOTER)
    delivered = []

    async def deliver(svc, res, phone_text=None):
        delivered.append((res, phone_text))

    monkeypatch.setattr(W, "_run_worker", worker)
    monkeypatch.setattr(W, "deliver", deliver)
    J.save({"id": jid, "status": "queued", "issue": "fix it now", "created": 2, "attempt": 1})
    asyncio.run(W.run_job(jid))
    return delivered


def test_a_failed_worker_is_sorted_and_its_lines_never_spoken(run, monkeypatch):
    out = {"rc": 1, "timed_out": False, "text": "", "error": "failed"}
    _worker_run(run, monkeypatch, out)
    assert J.load("j2")["sort"] == NOT_SORTED == _result("j2")["sort"]


def test_a_timed_out_worker_with_a_report_never_speaks_its_lines(run, monkeypatch):
    out = {"rc": None, "timed_out": True, "text": REPORT + "\n" + FOOTER, "error": "timed out"}
    [(voice, phone)] = _worker_run(run, monkeypatch, out)
    assert J.load("j2")["sort"] == REPO_BUG == _result("j2")["sort"]
    assert voice["status"] == "failed" and voice["summary"] == REPORT
    assert _result("j2")["summary"] == REPORT
    for word in ("scope:", "kind:", "reason:"):
        assert word not in json.dumps(voice) + phone


def test_a_report_of_only_sort_like_lines_says_no_result(run):
    [(voice, phone)] = run("Reason: x\nreason: y")
    assert J.load("j1")["sort"] == NOT_SORTED
    assert voice["summary"] == "no result" == _result("j1")["summary"]
    assert "reason" not in (json.dumps(voice) + phone).lower()


# An invented address: the leak scanner finds an IPv4 address by its shape.
PLANTED = ".".join(("10", "9", "8", "7"))


def test_a_reason_that_leaks_is_replaced_before_it_is_kept(run):
    leaky = REPORT + "\nscope: repo\nkind: bug\nreason: the key " + PLANTED + " was wrong"
    sort, rest = G.parse_sort(leaky, persona_only=False)
    assert sort == {"scope": "repo", "kind": "bug", "reason": G.PRIVATE_REASON} and rest == REPORT
    assert G.PRIVATE_REASON == "its reason held something private"
    # the whole reason is scanned, not only what is kept of it
    long = REPORT + "\nscope: repo\nkind: bug\nreason: " + "a " * 99 + PLANTED
    assert G.parse_sort(long, persona_only=False)[0]["reason"] == G.PRIVATE_REASON
    run(leaky)
    assert J.load("j1")["sort"]["reason"] == G.PRIVATE_REASON
    for name in ("issue.json", "result.json"):
        stored = json.loads(Path(J.jdir("j1"), name).read_text())
        assert PLANTED not in json.dumps(stored.get("sort")), name


def test_the_scope_words_have_one_source():
    assert J.NOT_SORTED["scope"] in J.SCOPES and G.NOT_SORTED is J.NOT_SORTED
    for scope in J.SCOPES:
        assert G.SORT_LINES[0].fullmatch(f"scope: {scope}")


def test_persona_only_is_personal(run):
    sort, rest = G.parse_sort(REPORT + "\n" + FOOTER, persona_only=True)
    assert (sort, rest) == ({**REPO_BUG, "scope": "personal"}, REPORT)
    assert G.parse_sort(REPORT, persona_only=True) == (NOT_SORTED, REPORT)
    # a job with no code commit (only the persona copy changed) is personal, its kind and reason
    # kept; one with a code commit keeps its scope
    run(REPORT + "\n" + FOOTER, {**READY, "needs_restart": False})
    assert J.load("j1")["sort"] == {**REPO_BUG, "scope": "personal"}
    run(REPORT + "\n" + FOOTER, {**READY, "needs_restart": True}, jid="j2")
    assert J.load("j2")["sort"] == REPO_BUG


def test_sort_stored_in_issue_and_result_not_in_tool_results(run, monkeypatch, update_script):
    [(voice, _)] = run(REPORT + "\n" + FOOTER)
    assert J.load("j1")["sort"] == REPO_BUG == _result("j1")["sort"]
    assert list(voice) == ["job_id", "status", "summary", "changes", "say", "next"]
    assert voice["summary"] == REPORT and _result("j1")["summary"] == REPORT
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    tools = [J.status("j1"), J.status(), J.install("j1", False)]
    J.set_status("j1", "ready")
    update_script()
    monkeypatch.setattr(J.subprocess, "Popen", lambda argv, **kw: None)
    tools.append(J.install("j1", True))
    tools.append(J.cancel("j1"))
    assert tools[3]["status"] == "installing"
    for res in tools:
        text = json.dumps(res)
        assert "sort" not in text and "the timer said" not in text, res


# ---------------------------------------------------------------- the prompt
def test_the_prompt_ends_with_the_three_sort_lines():
    text = (FOLDER / "PROMPT.md").read_text()
    assert text.rstrip("\n").endswith(
        "End your final report with exactly these three lines, in this order: `scope: repo` or "
        "`scope: personal` (repo: a bug fix or a feature anyone would want; personal: a tweak for "
        "this house only), `kind: bug` or `kind: feature`, and `reason: ` followed by one line."
    )
    assert leaks.find(text) == []


# ---------------------------------------------------------------- proposals
def test_proposals_lists_installed_repo_jobs(command_context, capsys):
    cmd = command_context()
    SV.get(cmd)
    command = MS.plugin.commands["proposals"]
    assert command.fn(cmd, []) == 0
    assert capsys.readouterr().out == "no proposals\n"
    for jid, created, status, sort in [
        ("a1", 1, "installed", REPO_BUG),
        ("a2", 2, "installed", {**REPO_BUG, "scope": "personal"}),
        ("a3", 3, "ready", REPO_BUG),  # not installed: not proposed
        ("a4", 4, "installed", None),  # from before sorting
        ("a5", 5, "installed", {"scope": "repo", "kind": "feature", "reason": "louder alarms"}),
        ("a6", 6, "rolled_back", REPO_BUG),
    ]:
        J.save(
            {
                "id": jid,
                "status": status,
                "issue": "x",
                "created": created,
                **({"sort": sort} if sort else {}),
            }
        )
    assert command.fn(cmd, []) == 0
    assert capsys.readouterr().out == (
        "a5  feature  louder alarms\na1  bug  the timer said seconds as minutes\n"
    )
    assert not os.path.exists(SV.current().data_dir / "proposed")


# ---------------------------------------------------------------- confirm_sorting
NEXT = (
    "Say what the fix does in one or two sentences and ask the user whether to install it now. "
    "If they say yes call improve_install with approve=true; if no, approve=false."
)
ASK = (
    " Tell the user how you filed it and ask whether that is right. If they want it the other "
    "way, call improve_sort with this job_id and scope repo or personal."
)


def _confirm(on: bool, monkeypatch):
    monkeypatch.setattr(SV.current(), "config", {**SV.current().config, "confirm_sorting": on})


def _ready(sort: dict | None, **more) -> dict:
    return {
        "status": "ready",
        "summary": REPORT,
        "diff_stat": " 1 file changed",
        **({"sort": sort} if sort else {}),
        **more,
    }


@pytest.mark.parametrize("sort", [REPO_BUG, NOT_SORTED, None])
def test_confirm_sorting_off_keeps_say_and_next_exact(app, monkeypatch, sort):
    assert FakeContext.for_plugin(FOLDER).config["confirm_sorting"] is False  # the default
    _confirm(False, monkeypatch)
    assert list(J._result_for_voice({"id": "j1"}, _ready(sort)).items()) == [
        ("job_id", "j1"),
        ("status", "ready"),
        ("summary", REPORT),
        ("changes", " 1 file changed"),
        ("say", "I have a fix ready: " + REPORT),
        ("next", NEXT),
    ]


@pytest.mark.parametrize(
    "sort,filed",
    [
        (
            REPO_BUG,
            " I filed this as a fix for everyone because the timer said seconds as minutes.",
        ),
        (
            {**REPO_BUG, "scope": "personal", "reason": "only this house wants it."},
            " I filed this as a personal tweak because only this house wants it.",
        ),
        (NOT_SORTED, " I filed this as a personal tweak: it was not sorted."),
    ],
)
def test_confirm_sorting_on_say_and_next_exact(app, monkeypatch, sort, filed):
    _confirm(True, monkeypatch)
    assert list(J._result_for_voice({"id": "j1"}, _ready(sort)).items()) == [
        ("job_id", "j1"),
        ("status", "ready"),
        ("summary", REPORT),
        ("changes", " 1 file changed"),
        ("say", "I have a fix ready: " + REPORT + filed),
        ("next", NEXT + ASK),
    ]


def test_confirm_sorting_on_keeps_the_persona_keys_and_texts(app, monkeypatch):
    persona = _ready(NOT_SORTED, persona_say="was: a. now: b.", needs_restart=False)
    _confirm(False, monkeypatch)
    off = J._result_for_voice({"id": "j1"}, persona)
    _confirm(True, monkeypatch)
    on = J._result_for_voice({"id": "j1"}, persona)
    assert list(on) == list(off)
    assert on["say"] == off["say"] + " I filed this as a personal tweak: it was not sorted."
    assert on["next"] == off["next"] + ASK


def test_confirm_sorting_leaves_a_failed_result_alone(app, monkeypatch):
    failed = {"status": "failed", "summary": "no", "reason": "the full check failed"}
    _confirm(False, monkeypatch)
    off = J._result_for_voice({"id": "j1"}, {**failed, "sort": REPO_BUG})
    _confirm(True, monkeypatch)
    assert J._result_for_voice({"id": "j1"}, {**failed, "sort": REPO_BUG}) == off


def test_the_run_speaks_the_sort_only_with_confirm_sorting(run, monkeypatch):
    [(voice, _)] = run(REPORT + "\n" + FOOTER)
    assert "filed" not in voice["say"]
    _confirm(True, monkeypatch)
    [(voice, _)] = run(REPORT + "\n" + FOOTER, jid="j2")
    assert voice["say"].endswith("because the timer said seconds as minutes.")
    assert "scope:" not in json.dumps(voice)


@pytest.mark.parametrize(
    "reason,filed",
    [
        # no word to say after "because": not sorted
        ("...", " I filed this as a personal tweak: it was not sorted."),
        (". . .", " I filed this as a personal tweak: it was not sorted."),
        # what the leak scanner flags is never said
        (
            "it reached " + PLANTED,
            " I filed this as a fix for everyone because its reason held something private.",
        ),
    ],
)
def test_the_spoken_sort_never_says_an_empty_or_private_reason(run, monkeypatch, reason, filed):
    _confirm(True, monkeypatch)
    [(voice, phone)] = run(REPORT + "\nscope: repo\nkind: bug\nreason: " + reason)
    assert voice["say"] == "I have a fix ready: " + REPORT + filed
    assert "because ." not in voice["say"] and PLANTED not in json.dumps(voice) + phone


# ---------------------------------------------------------------- improve_sort
SORT_SPEC = {
    "domain": "system",
    "mode": "sync",
    "args": {"job_id": "string", "scope": "string"},
    "arg_descriptions": {
        "job_id": "the ready job",
        "scope": "repo (a fix or feature anyone would want) or personal (a tweak for this house "
        "only)",
    },
    "returns": "{job_id, status: sorted, scope}",
    "description": "Change how a ready self-improvement fix is filed: repo or personal. Use it "
    "when the user says you filed a fix the wrong way.",
}


def test_improve_sort_declared_only_with_the_setting():
    tool = MS.plugin.tools["improve_sort"]
    assert dict(tool.spec) == SORT_SPEC
    assert (tool.setting, tool.trusted, tool.stateful, tool.timeout_s, tool.lead) == (
        "confirm_sorting",
        True,
        True,
        5.0,
        False,
    )
    # the four tools are declared whatever the setting
    assert all(not MS.plugin.tools[n].setting for n in MS.plugin.tools if n != "improve_sort")
    assert FakeContext.for_plugin(FOLDER).config["confirm_sorting"] is False


def _job(jid, status, sort=REPO_BUG, created=1):
    J.save({"id": jid, "status": status, "issue": "x", "created": created, "sort": sort})
    J._write(os.path.join(J.jdir(jid), "result.json"), {"status": status, "sort": sort})


def test_improve_sort_results_exact(app):
    def call(**args):
        return list(asyncio.run(call_tool(MS.plugin, "improve_sort", app, **args)).items())

    _job("r1", "ready")
    _job("q1", "queued")
    _job("i1", "installed")
    # checked in order: not found, then not ready, then the scope
    assert call(job_id="nope", scope="everyone") == [("error", "not found")]
    assert call(job_id="", scope="repo") == [("error", "not found")]
    assert call(job_id="q1", scope="everyone") == [("error", "job is queued, not ready")]
    assert call(job_id="i1", scope="personal") == [("error", "job is installed, not ready")]
    for bad in ("everyone", "Repo", "", " repo"):
        assert call(job_id="r1", scope=bad) == [("error", "scope must be repo or personal")]
    assert J.load("r1")["sort"] == REPO_BUG and J.load("q1")["sort"] == REPO_BUG
    assert call(job_id="r1", scope="personal") == [
        ("job_id", "r1"),
        ("status", "sorted"),
        ("scope", "personal"),
    ]
    # only the scope changes; the job stays ready, and its result says the same
    personal = {**REPO_BUG, "scope": "personal"}
    assert J.load("r1")["sort"] == personal and J.load("r1")["status"] == "ready"
    assert _result("r1")["sort"] == personal
    assert call(job_id="r1", scope="repo")[1] == ("status", "sorted")
    assert J.load("r1")["sort"] == REPO_BUG


def test_improve_sort_sorts_a_job_from_before_sorting(app):
    J.save({"id": "o1", "status": "ready", "issue": "x", "created": 1})
    assert J.sort_job("o1", "repo") == {"job_id": "o1", "status": "sorted", "scope": "repo"}
    assert J.load("o1")["sort"] == {**NOT_SORTED, "scope": "repo"}

"""The claude_code hand-off run by Hermes Agent: the hermes plugin's agent (plugins/hermes/agent.py over launch.py, with
`agent = true`). It stays here, not in the plugin's tests, because it drives the runner through core's task registry
and live sessions. The plugin finds the program with
shutil.which(command) when it is loaded, so a fake `hermes` (handoff_fakes.FakeCLI) is put first on PATH before that;
every test checks runner.bin and the fake's own record of each run, so the refusing stand-in that check runs put on
PATH can never be what answered. Result dicts are compared with their key order: the trained model saw that shape."""
import asyncio
import dataclasses
import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from handoff_fakes import (AsyncioSpy, FakeCLI, Live, drop_markers, eventually, gone, hermes_stream, leaked,   # noqa: E402
                           no_sockets, run, server_args)
from speakrail import config, plugins   # noqa: E402
from speakrail.harness import async_results, drawer   # noqa: E402
from speakrail.harness import handoff_jobs, handoffs   # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES   # noqa: E402
from speakrail.plugins import TaskRegistry   # noqa: E402

# GNU nice ends with the OS text; uutils nice (newer runners) adds " (os error 2)"
NOT_FOUND = re.compile(r"No such file or directory( \(os error 2\))?$")

SHIPPED = Path(__file__).resolve().parents[2] / "plugins"
AGENT = "nova_plugins.hermes.agent"     # the plugin's runner, once loaded
LAUNCH = "nova_plugins.hermes.launch"   # and how it starts Hermes

# the hand-off's prompt texts as they are today, copied here so a changed word fails (they moved verbatim)
VOICE_SYS = ("You were called by a voice assistant on behalf of its user, who is talking to it out loud; the user will hear a "
             "short summary of your final message. Do the task. Make your FINAL message 1-4 short plain sentences with the "
             "outcome: what you did, what you found, anything the user must decide. No markdown, no code blocks, no lists, "
             "no long paths or ids unless they are the answer. Don't ask questions back unless you cannot go on; if you need "
             "a decision, say so in the final message. Never delete or overwrite the user's data, push code, spend money, "
             "rent machines or stop running services unless the task explicitly asks for it. You may use the terminal to "
             "inspect this computer; read and diagnose freely, but change things only when the task asks for it. Commands "
             "flagged as dangerous are blocked here: if one is needed, say what you would run and why.")
ESCALATE_SYS = (" You are the cheap first-line model. If the task needs deep reasoning, writing or debugging code, a long "
                "multi-step investigation, or you are unsure you can do it well, reply with exactly one line: "
                "ESCALATE: <one-sentence reason> and nothing else, before doing much work. Simple lookups, quick "
                "status checks and short factual answers you do yourself.")
HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
TOOLSETS = "web,file,session_search,memory,skills,todo"          # the agent_toolsets setting's default
CONV_HEAD = "\n\nThe conversation so far (speech recognition, may contain errors):\n"
NICE = min(19, os.nice(0) + 19)                                   # `nice -n 19` from our own niceness
CALL = SimpleNamespace(held=False, turn=SimpleNamespace(id=7))     # the reply a tool call came from (adopted)


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    dirs = drop_markers(tmp_path, monkeypatch)["plugin_dirs"]
    cfg(home=str(tmp_path / "home"), plugin_dirs=f"{SHIPPED}{os.pathsep}{dirs}",
        plugin_data_dir=str(tmp_path / "data"))
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(handoffs, "_registry", None)   # a server's life of its own: ids from 1
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("NOVA_TEST_VISIBLE", "yes")
    sockets = no_sockets(monkeypatch)
    yield tmp_path
    plugins.activate(plugins.Registry())
    assert sockets == []


def load_agent(tmp_path, **settings):
    """the hermes plugin loaded with its agent on (working in tmp_path unless agent_cwd says otherwise) as the active
    registry, as the server loads it at start-up; its HermesTasks, or None when it filled no slot"""
    # hidden: the argv these tests pin (a tracked session's: plugins/hermes/tests/test_sessions.py)
    entry = {"enabled": True, "agent": True, "agent_cwd": str(tmp_path), "session_handoff": "hidden", **settings}
    registry = plugins.load([SHIPPED], {"hermes": entry}, reserved_tools=CORE_TOOL_NAMES, context=plugins.app_context)
    plugins.activate(registry)
    agent = registry.built_slots.get("agent")
    return agent.run.__self__ if agent is not None else None


def agent_module():
    return sys.modules[AGENT]


@pytest.fixture
def hermes(env, monkeypatch):
    """hermes(*runs): the fake `hermes`, first on PATH; a held run left behind by a failing test is killed after it"""
    made = []

    def make(*runs):
        made.append(FakeCLI(env, "hermes", *runs, show_env=("NOVA_TEST_VISIBLE",)).on_path(monkeypatch))
        return made[-1]
    yield make
    for fake in made: fake.kill_leftovers()


class Runner:
    """the HermesTasks the hermes plugin builds with these settings, its tasks started on a task registry as the session
    starts them (so the runner is driven only through run(job)), and the results the registry delivered"""

    def __init__(self, tmp_path, fake=None, **settings):
        self.results = {}
        self.r = load_agent(tmp_path, **settings)
        assert type(self.r) is agent_module().HermesTasks
        if fake is not None: assert self.r.bin == str(fake.bin)
        self.log = tmp_path / "data" / "hermes" / "claude_tasks.jsonl"
        self.registry, self.shown = TaskRegistry(), {}
        self.registry.attach("test", lambda tool, tid, result, elapsed_s: self.results.__setitem__(tid, result))

    def start(self, task, context="", conversation=""):
        return handoff_jobs.start_job(self.registry, self.r, task=task, context=context, conversation=conversation,
                                      tool="claude_code", session_id="session", session_key="test",
                                      conversation_key="test#0", asker_private=False)

    def cancel(self, tid):
        return self.registry.cancel("test", tid)

    def task(self, tid):
        """a finished task: the registry's status, the logged model, what its run showed in the drawer first"""
        rec = next(r for r in self.records() if r["task_id"] == tid)
        t = {"status": self.registry.status("test", tid)["tasks"][0]["status"], "model": rec["model"],
             "shown": self.shown[tid]}
        return {**t, "escalated": True} if "escalated_from" in rec else t

    def ended(self, tid):
        """the run has ended: it logs its record last"""
        return any(r["task_id"] == tid for r in self.records())

    async def ask(self, task, context="", conversation="", timeout=5.0):
        tid = self.start(task, context, conversation)
        await asyncio.sleep(0)                                       # one step: the run's first, before anything it awaits
        self.shown[tid] = next((r["detail"] for r in self.registry.running() if r["task_id"] == tid), None)
        assert await eventually(lambda: tid in self.results, timeout)
        return self.results[tid]

    def records(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def sessions(self):
        """{model: Hermes session id} the runner resumes for this registry's conversation; it keeps no other key"""
        assert {key for key, _ in self.r.sessions} <= {"test#0"}
        return {model: sid for (_, model), (sid, _policy) in self.r.sessions.items()}


def ids(runner):
    """{(conversation_key, model): Hermes session id} of what the runner may resume, without the policies"""
    return {key: sid for key, (sid, _policy) in runner.sessions.items()}


def runner_of(lv):
    """the session's claude_code runner (the plugin's provider behind what core read of it at load), or None"""
    agent = lv.s.handoff_runners.get("claude_code")
    return agent.run.__self__ if agent is not None else None


def tasks_of(lv):
    """the session's hand-offs as the task registry lists them, by id"""
    return {t["task_id"]: t for t in lv.s.task_registry.status(lv.s.session_key)["tasks"]}


def logged(lv, tid):
    """the session's run of task tid has ended: it logs its record last"""
    f = Path(config.CFG.plugin_data_dir) / "hermes" / "claude_tasks.jsonl"
    return f.exists() and any(json.loads(x)["task_id"] == tid for x in f.read_text().splitlines())


def argv(fake, model, toolsets=TOOLSETS, turns="30"):
    return [str(fake.bin), "chat", "--query-file", "-", "--format", "stream-json", "--source", "tool", "--max-turns",
            turns, "-t", toolsets, "--provider", "anthropic", "-m", model]


def items(d):
    return list(d.items())


# ------------------------------------------------------------------ the first run: Haiku, the child process
def test_the_first_run_is_haiku_with_this_argv_stdin_env_niceness_and_its_own_process_group(hermes, env):
    fake = hermes(run(stdout=hermes_stream("The disk is 41% full.")))

    async def go():
        rn = Runner(env, fake)
        res = await rn.ask("check the disk", "the big one", "user: check the disk")
        return rn, res

    rn, res = asyncio.run(go())
    (r,) = fake.ran(1)
    assert items(res) == [("task_id", "c1"), ("answer", "The disk is 41% full.")]
    assert r["argv"] == argv(fake, HAIKU)
    prompt = "check the disk\n\nContext: the big one" + CONV_HEAD + "user: check the disk"
    assert r["stdin"] == VOICE_SYS + ESCALATE_SYS + "\n\n" + prompt
    assert r["nice"] == NICE
    assert r["pgid"] == r["pid"] != os.getpgid(0)
    assert r["cwd"] == str(env)
    assert leaked(r) == []                                          # every kind config.child_env and Hermes drop
    assert r["values"] == {"NOVA_TEST_VISIBLE": "yes"}              # the rest of the environment does reach it
    assert "ANTHROPIC_API_KEY" in r["env"]          # today: spawn uses hermes_env, which keeps the API key (Claude's drops it)
    (rec,) = rn.records()
    assert list(rec) == ["task_id", "asked_in", "task", "resume", "t_start", "runner", "model", "rc", "session_id", "tokens", "ms",
                         "stderr", "result", "elapsed_s"]
    assert (rec["task"], rec["resume"], rec["runner"], rec["model"], rec["rc"], rec["session_id"], rec["ms"],
            rec["stderr"], rec["result"]) == ("check the disk", None, "hermes", HAIKU, 0, "h-1", 1234, "", res)
    assert rec["asked_in"] == "session"                              # the asking session's id, not its key "test"
    assert rec["tokens"] == {"input": 120, "output": 30, "total": 150, "cache_read": 0, "cache_write": 0}
    t = rn.task("c1")
    assert (t["status"], t["model"], t["shown"], "escalated" in t) == ("done", HAIKU, "haiku, then sonnet", False)
    assert rn.sessions() == {HAIKU: "h-1"}


@pytest.mark.parametrize("setting", [None, "web"], ids=["default", "setting"])
def test_the_agent_toolsets_setting_reaches_the_child(hermes, env, setting):
    """read when the plugin is loaded (before the move: once, when hermes_tasks was imported)"""
    fake = hermes(run(stdout=hermes_stream("ok")))

    async def go():
        await Runner(env, fake, **({"agent_toolsets": setting} if setting else {})).ask("check the disk")

    asyncio.run(go())
    (r,) = fake.ran(1)
    assert r["argv"][r["argv"].index("-t") + 1] == (setting or TOOLSETS)


def test_the_streamed_text_counts_when_the_result_has_none(hermes, env):
    fake = hermes(run(stdout=hermes_stream("", texts=["Looking.", "The disk is fine."])))

    async def go():
        return await Runner(env, fake).ask("check the disk")

    assert items(asyncio.run(go())) == [("task_id", "c1"), ("answer", "The disk is fine.")]
    fake.ran(1)


# ------------------------------------------------------------------ escalation
@pytest.mark.parametrize("said", ["ESCALATE: needs a long investigation", "  escalate - too big for me",
                                  "ESCALATE: " + "r" * 400], ids=["colon", "loose", "long-reason"])
def test_escalate_reruns_on_sonnet_in_a_fresh_session_with_the_reason_in_the_prompt(hermes, env, said):
    fake = hermes(run(stdout=hermes_stream("The logs are clean.", session_id="h-s1")),     # a named Sonnet task first
                  run(stdout=hermes_stream("The disk is fine.", session_id="h-h0")),       # then a Haiku task
                  run(stdout=hermes_stream(said, session_id="h-h1")),
                  run(stdout=hermes_stream("Fixed it.", session_id="h-s2")))

    async def go():
        rn = Runner(env, fake)
        await rn.ask("ask sonnet about the logs")
        await rn.ask("check the disk")
        res = await rn.ask("why does the build fail")
        return rn, res

    rn, res = asyncio.run(go())
    _, _, first, second = fake.ran(4)
    assert items(res) == [("task_id", "c3"), ("answer", "Fixed it.")]
    assert first["argv"] == argv(fake, HAIKU) + ["--resume", "h-h0"]
    assert first["stdin"] == VOICE_SYS + ESCALATE_SYS + "\n\nwhy does the build fail"
    # Sonnet, without --resume although this runner has a Sonnet session (h-s1), and the reason in the prompt
    assert second["argv"] == argv(fake, SONNET)
    reason = said.strip()[:300]                                      # the reason is cut at 300 characters
    assert second["stdin"] == (VOICE_SYS + "\n\nwhy does the build fail\n\nA cheaper model tried this first and said: "
                               + reason + ". Do the task properly.")
    rec = rn.records()[2]
    assert list(rec) == ["task_id", "asked_in", "task", "resume", "t_start", "runner", "model", "rc", "session_id", "tokens", "ms",
                         "stderr", "escalated_from", "escalate_reason", "result", "elapsed_s"]
    # the record says resume None after the escalation, though the Haiku run resumed h-h0
    assert (rec["resume"], rec["model"], rec["session_id"], rec["escalated_from"], rec["escalate_reason"]) == (
        None, SONNET, "h-s2", HAIKU, reason)
    assert rn.sessions() == {SONNET: "h-s2", HAIKU: "h-h1"}
    t = rn.task("c3")
    assert (t["status"], t["model"], t["escalated"]) == ("done", SONNET, True)


@pytest.mark.parametrize("first,reason,told,detail,haiku_session", [
    (run(stderr="boom\n", exit=1), "failed", "failed", "boom", None),                  # nothing on stdout: stderr
    (run(stdout=hermes_stream("half done", exit_code=1)), "failed", "failed", "half done", "h-1"),   # exit_code
    (run(exit=3), "failed", "failed", "exit code 3", None),
    (run(stdout="this is not json"), "returned no usable answer", "failed (returned no usable answer)",
     "this is not json", None),   # no result line
], ids=["stderr", "result-exit-code", "silent-exit", "no-result"])
def test_an_error_on_the_first_run_escalates_with_its_fixed_wording_as_the_reason(hermes, env, first, reason, told,
                                                                                   detail, haiku_session):
    """the second model is told the kind of failure, never its raw text, which goes to the log record only; a failed
    run that named a session still records it"""
    fake = hermes(first, run(stdout=hermes_stream("Done.", session_id="h-s")))

    async def go():
        rn = Runner(env, fake)
        return rn, await rn.ask("check the disk")

    rn, res = asyncio.run(go())
    _, second = fake.ran(2)
    assert items(res) == [("task_id", "c1"), ("answer", "Done.")]
    assert second["argv"] == argv(fake, SONNET)
    # the plain wording would read "failed (failed)": only another wording is given in brackets
    assert second["stdin"] == (VOICE_SYS + "\n\ncheck the disk\n\nA cheaper model tried this first and "
                               + told + ". Do the task properly.")
    (rec,) = rn.records()
    assert (rec["escalate_reason"], rec["escalate_detail"]) == (reason, detail)
    assert rn.sessions() == {**({HAIKU: haiku_session} if haiku_session else {}), SONNET: "h-s"}


def test_when_sonnet_fails_too_its_wording_is_the_result_and_both_texts_are_logged(hermes, env):
    fake = hermes(run(stderr="haiku broke", exit=1), run(stderr="sonnet broke", exit=1))

    async def go():
        rn = Runner(env, fake)
        return rn, await rn.ask("check the disk")

    rn, res = asyncio.run(go())
    fake.ran(2)
    assert items(res) == [("task_id", "c1"), ("error", "failed")]
    assert rn.task("c1")["status"] == "failed"
    (rec,) = rn.records()
    assert (rec["escalate_detail"], rec["error_detail"]) == ("haiku broke", "sonnet broke")


@pytest.mark.parametrize("task,conversation,model", [
    ("ask opus whether to refactor", "", OPUS),
    ("not sonnet, use opus for this", "", OPUS),                     # the last name said counts
    ("use the haikus for this", "", HAIKU),                          # a named Haiku is final too
    ("check it", "user: ask sonnet please", SONNET),                 # the user's last words when the task names none
    ("ask opus", "user: ask sonnet please", OPUS),                   # the task text first
    ("ask sonet about it", "", SONNET),                              # a speech-recognition slip still names Sonnet
], ids=["opus", "last-name", "haiku-named", "from-conversation", "task-first", "sonet"])
def test_a_named_model_is_final(hermes, env, task, conversation, model):
    """the named model runs without ESCALATE_SYS; ESCALATE from it is the answer and an error is the result"""
    fake = hermes(run(stdout=hermes_stream("ESCALATE: too hard")), run(stderr="broke", exit=1))

    async def go():
        rn = Runner(env, fake)
        return rn, [await rn.ask(task, conversation=conversation), await rn.ask(task, conversation=conversation)]

    rn, (said, failed) = asyncio.run(go())
    runs = fake.ran(2)
    assert [r["argv"][:len(argv(fake, model))] for r in runs] == [argv(fake, model)] * 2
    assert [leaked(r) for r in runs] == [[], []]
    assert ESCALATE_SYS not in runs[0]["stdin"] and runs[0]["stdin"].startswith(VOICE_SYS + "\n\n" + task)
    assert items(said) == [("task_id", "c1"), ("answer", "ESCALATE: too hard")]
    assert items(failed) == [("task_id", "c2"), ("error", "failed")]
    assert rn.records()[1]["error_detail"] == "broke"
    assert [rn.task(tid)["shown"] for tid in ("c1", "c2")] == [model] * 2


@pytest.mark.parametrize("setting,escalates", [(SONNET, False), (HAIKU, True)])
def test_the_agent_model_setting_is_final_unless_it_is_haiku(hermes, env, setting, escalates):
    fake = hermes(run(stdout=hermes_stream("ESCALATE: too hard")), run(stdout=hermes_stream("Done.")))

    async def go():
        return await Runner(env, fake, agent_model=setting).ask("check the disk")

    res = asyncio.run(go())
    runs = fake.ran(2 if escalates else 1)
    assert runs[0]["argv"] == argv(fake, setting)
    assert (ESCALATE_SYS in runs[0]["stdin"]) is escalates
    assert items(res) == [("task_id", "c1"), ("answer", "Done." if escalates else "ESCALATE: too hard")]


@pytest.mark.parametrize("setting,first", [(SONNET, SONNET), ("", HAIKU)], ids=["named", "empty"])
def test_the_frontier_model_setting_does_not_change_the_hand_offs_model(hermes, env, setting, first):
    """ask_frontier's model is its own setting: naming it leaves the hand-off's run as agent_model says"""
    fake = hermes(run(stdout=hermes_stream("Done.")))

    async def go():
        return await Runner(env, fake, agent_model=setting, frontier_model=OPUS).ask("check the disk")

    asyncio.run(go())
    assert fake.ran(1)[0]["argv"] == argv(fake, first)


@pytest.mark.parametrize("provider,tail", [("openrouter", ["--provider", "openrouter", "-m"]), ("", ["-m"])],
                         ids=["openrouter", "hermes-default"])
def test_the_provider_setting_reaches_every_run(hermes, env, provider, tail):
    """"" = Hermes' own default provider: no --provider at all (launch.argv)"""
    fake = hermes(run(stdout=hermes_stream("ESCALATE: too hard")), run(stdout=hermes_stream("Done.")))

    async def go():
        return await Runner(env, fake, provider=provider).ask("check the disk")

    asyncio.run(go())
    runs = fake.ran(2)
    assert [r["argv"][r["argv"].index("-t") + 2:] for r in runs] == [tail + [HAIKU], tail + [SONNET]]


@pytest.mark.parametrize("entry,fills", [({}, False), ({"agent": False}, False), ({"agent": True}, True)],
                         ids=["default", "off", "on"])
def test_agent_false_leaves_the_slot_free(hermes, env, entry, fills):
    """the plugin on with `agent` off (its default) offers no hand-off and keeps its helper; only `agent = true` fills
    the slot, and its hand-off runs. Before the move the old delegate setting picked the runner: no setting of core's
    does now. The hand-off works in tmp_path and ends before the session closes: one still starting its child when
    asyncio.run cancels it never ends (CPython 3.12), and whether `~` exists depends on which conftest ran last"""
    fake = hermes(run(stdout=hermes_stream("unused")))
    table = {"enabled": True, "agent_cwd": str(env), **entry}
    registry = plugins.load([SHIPPED], {"hermes": table}, reserved_tools=CORE_TOOL_NAMES, context=plugins.app_context)
    plugins.activate(registry)

    async def go():
        lv = Live(env / "session", trusted=True)
        try:
            declared = lv.s.ctx.render().count("declaration:claude_code{")
            called = await lv.s._run_tool(CALL, "claude_code", {"task": "x"})
            assert await eventually(lambda: not lv.s.task_registry.running(), timeout=10)
            return declared, called
        finally:
            await lv.s.close()

    declared, called = asyncio.run(go())
    assert [s.state for s in registry.statuses if s.name == "hermes"] == ["on"]
    assert ("agent" in registry.built_slots, registry.built_slots.get("helper") is not None) == (fills, True)
    assert (declared, called) == ((1, {"task_id": "c1"}) if fills else (0, {"status": "unavailable"}))
    assert len(fake.ran(int(fills))) == int(fills)


@pytest.mark.parametrize("behaviour,detail", [
    (run(stderr="a" * 700 + "b" * 300 + "\n", exit=1), "b" * 300),                 # the last 300 characters of stderr
    (run(stdout=hermes_stream("c" * 1000, exit_code=1)), "c" * 400),                # the text is cut at 400
], ids=["long-stderr", "long-error"])
def test_a_failed_run_logs_the_stderr_tail_and_the_cut_text(hermes, env, behaviour, detail):
    fake = hermes(behaviour)

    async def go():
        rn = Runner(env, fake)
        return rn, await rn.ask("ask opus to check the disk")   # a named model: its error is the result

    rn, res = asyncio.run(go())
    assert items(res) == [("task_id", "c1"), ("error", "failed")]
    assert rn.records()[0]["error_detail"] == detail
    fake.ran(1)


def test_a_long_answer_is_cut_at_1500_characters(hermes, env):
    fake = hermes(run(stdout=hermes_stream("d" * 2000)))

    async def go():
        return await Runner(env, fake).ask("check the disk")

    assert items(asyncio.run(go())) == [("task_id", "c1"), ("answer", "d" * 1500)]
    fake.ran(1)


def test_the_first_result_event_of_a_stream_counts(hermes, env):
    fake = hermes(run(stdout=hermes_stream("first", session_id="h-a") + hermes_stream("second", session_id="h-b")))

    async def go():
        rn = Runner(env, fake)
        return rn, await rn.ask("check the disk")

    rn, res = asyncio.run(go())
    fake.ran(1)
    assert items(res) == [("task_id", "c1"), ("answer", "first")] and rn.sessions() == {HAIKU: "h-a"}


@pytest.mark.parametrize("stray", ["", json.dumps({"type": "text", "text": "ESCALATE: stray"}) + "\n",
                                   hermes_stream("stray", session_id="h-b")], ids=["nothing", "a-text", "a-result"])
def test_a_first_result_with_no_text_is_an_empty_answer_and_never_escalates(hermes, env, stray):
    """the run's result is an empty answer, which the registry gives the model as no usable answer;
    nothing after the result line, a stray ESCALATE included, reruns it on Sonnet"""
    fake = hermes(run(stdout=hermes_stream("", session_id="h-a") + stray))

    async def go():
        rn = Runner(env, fake)
        return rn, await rn.ask("check the disk")

    rn, res = asyncio.run(go())
    fake.ran(1)
    assert items(res) == [("task_id", "c1"), ("error", "returned no usable answer")]
    (rec,) = rn.records()
    assert (rec["model"], rec["result"], "escalated_from" in rec) == (HAIKU, {"task_id": "c1", "answer": ""}, False)
    assert rn.sessions() == {HAIKU: "h-a"}


# ------------------------------------------------------------------ resume, per model
def test_resume_is_per_model(hermes, env):
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")), run(stdout=hermes_stream("two", session_id="h-2")),
                  run(stdout=hermes_stream("three", session_id="h-3")), run(stdout=hermes_stream("four", session_id="h-4")))

    async def go():
        rn = Runner(env, fake)
        for task in ("check the disk", "ask sonnet about the logs", "and the memory?", "sonnet again: and the cpu?"):
            await rn.ask(task)
        return rn

    rn = asyncio.run(go())
    runs = fake.ran(4)
    assert [r["argv"][len(argv(fake, HAIKU)):] for r in runs] == [[], [], ["--resume", "h-1"], ["--resume", "h-2"]]
    assert [r["argv"][r["argv"].index("-m") + 1] for r in runs] == [HAIKU, SONNET, HAIKU, SONNET]
    assert [rec["resume"] for rec in rn.records()] == [None, None, "h-1", "h-2"]
    assert rn.sessions() == {HAIKU: "h-3", SONNET: "h-4"}


# ------------------------------------------------------------------ resume, only with the flags it was made with (15C)
ASK_SONNET = ("ask sonnet about the logs", "ask sonnet about the memory", "ask sonnet about the cpu")   # never escalates


@pytest.mark.parametrize("change", [("toolsets", "web"), ("provider", "openrouter")], ids=["toolsets", "provider"])
def test_a_changed_setting_between_two_handoffs_starts_a_new_session(hermes, env, change, caplog):
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")), run(stdout=hermes_stream("two", session_id="h-2")))

    async def go():
        rn = Runner(env, fake)
        await rn.ask(ASK_SONNET[0])
        setattr(rn.r, *change)
        await rn.ask(ASK_SONNET[1])
        return rn

    with caplog.at_level(logging.INFO):
        rn = asyncio.run(go())
    first, second = fake.ran(2)
    assert "--resume" not in first["argv"] and "--resume" not in second["argv"]
    assert [r.getMessage() for r in caplog.records if "settings changed" in r.getMessage()] == [
        "settings changed: the follow-up starts a new Hermes session"]
    assert rn.sessions() == {SONNET: "h-2"}


def test_a_flag_added_to_the_runs_argv_changes_the_resume_policy(hermes, env, monkeypatch, caplog):
    """the policy is read off the argv itself: no list of flags beside it to keep in step"""
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")), run(stdout=hermes_stream("two", session_id="h-2")))

    async def go():
        rn = Runner(env, fake)
        await rn.ask(ASK_SONNET[0])
        launch = sys.modules[type(rn.r).__module__].launch
        made = launch.argv
        monkeypatch.setattr(launch, "argv", lambda *a, **k: made(*a, **k, extra=("--ignore-rules",)))
        await rn.ask(ASK_SONNET[1])

    with caplog.at_level(logging.INFO):
        asyncio.run(go())
    assert "--resume" not in fake.ran(2)[1]["argv"]
    assert "settings changed: the follow-up starts a new Hermes session" in caplog.text


@pytest.mark.parametrize("refused", [2, 3])
def test_a_refused_resume_starts_exactly_one_new_session_for_the_same_job(hermes, env, refused, caplog):
    """fact 5: Hermes refuses a resume before any turn runs (exit 2: a creation flag differs; exit 3: the session is
    `unknown`); the job then runs once in a new session: 2 runs for it, 1 turn (the refused run prints no result)"""
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")), run(stderr="refused\n", exit=refused),
                  run(stdout=hermes_stream("two", session_id="h-2")))

    async def go():
        rn = Runner(env, fake)
        await rn.ask(ASK_SONNET[0])
        return rn, await rn.ask(ASK_SONNET[1])

    with caplog.at_level(logging.INFO):
        rn, res = asyncio.run(go())
    _, refused_run, new = fake.ran(3)
    assert refused_run["argv"][-2:] == ["--resume", "h-1"] and "--resume" not in new["argv"]
    assert new["argv"] == argv(fake, SONNET) and new["stdin"] == refused_run["stdin"]
    assert items(res) == [("task_id", "c2"), ("answer", "two")]
    said = [r.getMessage() for r in caplog.records if "resume refused" in r.getMessage()]
    assert said == [f"resume refused (exit {refused}), started a new session"]
    assert rn.sessions() == {SONNET: "h-2"}
    trace = [{k: rec.get(k) for k in ("resume", "resume_refused", "session_id")} for rec in rn.records()]
    assert trace == [{"resume": None, "resume_refused": None, "session_id": "h-1"},
                     {"resume": "h-1", "resume_refused": refused, "session_id": "h-2"}]


def test_a_new_session_that_fails_too_gives_the_usual_error_and_no_third_run(hermes, env):
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")), run(stderr="refused\n", exit=2),
                  run(stderr="refused\n", exit=2))

    async def go():
        rn = Runner(env, fake)
        await rn.ask(ASK_SONNET[0])
        return await rn.ask(ASK_SONNET[1])

    res = asyncio.run(go())
    assert "--resume" not in fake.ran(3)[2]["argv"]
    assert items(res) == [("task_id", "c2"), ("error", "failed")]


def test_a_refused_id_leaves_the_resume_map_even_when_its_new_session_fails_too(hermes, env):
    """the next follow-up does not pay for the refused id again: it starts a new session at once"""
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")), run(stderr="refused\n", exit=2),
                  run(stderr="refused\n", exit=2), run(stdout=hermes_stream("three", session_id="h-3")))

    async def go():
        rn = Runner(env, fake)
        await rn.ask(ASK_SONNET[0])
        await rn.ask(ASK_SONNET[1])
        kept = rn.sessions()
        return kept, await rn.ask(ASK_SONNET[2]), rn.sessions()

    kept, res, after = asyncio.run(go())
    assert "--resume" not in fake.ran(4)[3]["argv"]
    assert (kept, items(res), after) == ({}, [("task_id", "c3"), ("answer", "three")], {SONNET: "h-3"})


def test_a_session_one_of_this_servers_running_jobs_holds_is_never_resumed(hermes, env, caplog):
    fake = hermes(run(stdout=hermes_stream("one", session_id="h-1")),
                  run(stdout=hermes_stream("two", session_id="h-1"), hold=True),
                  run(stdout=hermes_stream("three", session_id="h-3")))

    async def go():
        rn = Runner(env, fake)
        await rn.ask(ASK_SONNET[0])
        held = rn.start(ASK_SONNET[1])
        assert await eventually(lambda: len(fake.runs()) == 2)
        third = await rn.ask(ASK_SONNET[2])
        fake.release()
        assert await eventually(lambda: held in rn.results)
        return third

    with caplog.at_level(logging.INFO):
        third = asyncio.run(go())
    runs = fake.ran(3)
    assert runs[1]["argv"][-2:] == ["--resume", "h-1"] and "--resume" not in runs[2]["argv"]
    assert items(third) == [("task_id", "c3"), ("answer", "three")]
    assert [r.getMessage() for r in caplog.records if "in use" in r.getMessage()] == [
        "the session to resume is in use by a running job: the follow-up starts a new Hermes session"]


def test_the_resume_map_keeps_the_newest_conversations_up_to_its_bound(env, hermes):
    """13A review: the map grew with every conversation; past RESUME_KEEP the oldest goes"""
    hermes(run(stdout=hermes_stream("unused")))      # a program for the plugin to find: CI has no real one
    agent_module()
    resume = sys.modules[AGENT.rsplit(".", 1)[0] + ".resume"]
    rn = Runner(env)
    for n in range(resume.RESUME_KEEP + 1):
        rn.r.keep((f"live-{n}#0", HAIKU), f"h-{n}", ("policy",))
    assert len(rn.r.sessions) == resume.RESUME_KEEP == 64
    assert ("live-0#0", HAIKU) not in rn.r.sessions and rn.r.sessions[("live-64#0", HAIKU)] == ("h-64", ("policy",))


# ------------------------------------------------------------------ the budget, cancel, a missing program
def budget_runs_out(monkeypatch, fake) -> AsyncioSpy:
    """launch's asyncio as a spy: each run's limit (the budget the code asks for) runs out once that run has
    recorded itself, so the kill tests need no short budget and no timing margin"""
    spy = AsyncioSpy()
    spy.expire = lambda: len(fake.runs()) >= len(spy.waits)
    monkeypatch.setattr(sys.modules[LAUNCH], "asyncio", spy)
    return spy


@pytest.mark.parametrize("entry,cwd,budget", [({}, "WORK", 300.0), ({"agent_cwd": "~/work", "agent_budget_s": 7.0},
                                                                   "~/work", 7.0)], ids=["defaults", "settings"])
def test_the_agent_takes_its_folder_working_directory_and_budget_from_its_settings(env, hermes, entry, cwd, budget):
    """the plugin's data folder for its log, agent_cwd with ~ expanded (empty: a folder of its own under the data folder, made on demand), agent_budget_s for
    each run and twice that as the slot's limit (one escalation)"""
    hermes(run(stdout=hermes_stream("unused")))      # a program for the plugin to find: CI has no real one
    built = load_agent(env, **{"agent_cwd": "", **entry})
    agent = plugins.current().built_slots["agent"]
    assert (built.log_dir, built.cwd, built.timeout_s, built.budget, agent.limit_s) == (
        str(env / "data" / "hermes"),
        str(env / "data" / "hermes" / "work") if cwd == "WORK" else os.path.expanduser(cwd), budget, budget, 2 * budget)
    if cwd == "WORK":
        assert os.path.isdir(built.cwd) and built.cwd != os.path.expanduser("~")


@pytest.mark.parametrize("budget", [None, 1000.0], ids=["default-300", "setting"])
def test_the_budget_kills_the_group_with_sigterm_and_says_timed_out(hermes, env, monkeypatch, budget):
    fake = hermes(run(stdout=hermes_stream("late"), hold=True))
    rn = Runner(env, fake, **({"agent_budget_s": budget} if budget else {}))
    spy = budget_runs_out(monkeypatch, fake)                         # launch is loaded with the plugin

    async def go():
        res = await rn.ask("ask opus to check the disk", timeout=20)  # a named model: no escalation after the timeout
        (r,) = fake.ran(1)
        return rn, res, r, await gone(r["pid"], r["kid"], timeout=20)

    rn, res, r, killed = asyncio.run(go())
    limit = budget or 300.0
    assert (rn.r.timeout_s, rn.r.budget, spy.waits) == (limit, limit, [limit])
    assert killed and fake.terminated(r["pid"])                      # SIGTERM to the group, not SIGKILL
    assert items(res) == [("task_id", "c1"), ("error", "timed out")]
    (rec,) = rn.records()
    assert list(rec) == ["task_id", "asked_in", "task", "resume", "t_start", "runner", "model", "error_detail", "result", "elapsed_s"]
    assert rec["error_detail"] == "timed out"


def test_a_first_run_over_the_budget_escalates_and_sonnet_gets_the_same_budget(hermes, env, monkeypatch):
    fake = hermes(run(stdout=hermes_stream("late"), hold=True))
    rn = Runner(env, fake)
    spy = budget_runs_out(monkeypatch, fake)

    async def go():
        res = await rn.ask("check the disk", timeout=20)
        runs = fake.ran(2)
        return rn, res, runs, await gone(*(p for r in runs for p in (r["pid"], r["kid"])), timeout=20)

    rn, res, runs, killed = asyncio.run(go())
    assert killed and spy.waits == [300.0, 300.0]                    # each run has the whole budget
    assert items(res) == [("task_id", "c1"), ("error", "timed out")]
    assert [r["argv"] for r in runs] == [argv(fake, HAIKU), argv(fake, SONNET)]
    assert runs[1]["stdin"].endswith("failed (timed out). Do the task properly.")
    (rec,) = rn.records()
    assert (rec["model"], rec["escalate_reason"]) == (SONNET, "timed out")


def test_cancel_kills_the_group_with_sigterm_and_logs_it(hermes, env):
    fake = hermes(run(stdout=hermes_stream("late"), hold=True))

    async def go():
        rn = Runner(env, fake)
        rn.start("check the disk")
        assert await eventually(lambda: fake.runs(), 20)
        answers = [rn.cancel("c1"), rn.cancel("c1"), rn.cancel("c9")]
        (r,) = fake.ran(1)
        killed = await gone(r["pid"], r["kid"], timeout=20)
        assert await eventually(lambda: rn.ended("c1"), 20)   # its end: a result would be in now
        return rn, answers, r, killed

    rn, answers, r, killed = asyncio.run(go())
    assert answers == [{"ok": True}, {"error": "already done"}, {"error": "not found"}]
    assert killed and fake.terminated(r["pid"]) and rn.results == {}
    (rec,) = rn.records()
    assert rec["cancelled"] is True and "result" not in rec


def test_a_cancel_during_the_escalated_run_kills_the_sonnet_run(hermes, env):
    """the task's process is the Sonnet run's by then (t["proc"] replaced)"""
    fake = hermes(run(stderr="haiku broke", exit=1), run(stdout=hermes_stream("late"), hold=True))

    async def go():
        rn = Runner(env, fake)
        rn.start("check the disk")
        assert await eventually(lambda: len(fake.runs()) == 2, 20)
        answer = rn.cancel("c1")
        _, second = fake.ran(2)
        killed = await gone(second["pid"], second["kid"], timeout=20)
        assert await eventually(lambda: rn.ended("c1"), 20)
        return rn, answer, second, killed

    rn, answer, second, killed = asyncio.run(go())
    assert answer == {"ok": True} and killed and fake.terminated(second["pid"]) and rn.results == {}
    (rec,) = rn.records()
    # the record names the run that was cancelled, Sonnet's, and how long the task had run; its keys are the escalated
    # record's, with cancelled and elapsed_s last
    assert list(rec) == ["task_id", "asked_in", "task", "resume", "t_start", "runner", "model", "rc", "session_id", "tokens",
                         "ms", "stderr", "escalated_from", "escalate_reason", "escalate_detail", "cancelled", "elapsed_s"]
    assert (rec["cancelled"], rec["model"], rec["resume"], rec["escalated_from"]) == (True, SONNET, None, HAIKU)
    # the cheaper model's numbers and stderr are not read as Sonnet's: the cancel came before Sonnet said any
    assert (rec["rc"], rec["session_id"], rec["tokens"], rec["ms"], rec["stderr"]) == (None, None, None, None, "")
    assert isinstance(rec["elapsed_s"], float) and "result" not in rec


def test_a_runner_that_cannot_start_its_child_says_so_logs_the_exception_uncut_and_does_not_escalate(hermes, env):
    """a cwd that does not exist: spawn raises an OSError, run's `except OSError` gives "could not start" (no
    escalation) and logs "<Type>: <message>" whole, however long"""
    fake = hermes(run(stdout=hermes_stream("Done.")))
    gone_dir = env / "no-such-dir" / ("d" * 200) / ("d" * 200)          # its message is over 400 characters

    async def go():
        rn = Runner(env, fake)
        rn.r.cwd = str(gone_dir)
        return rn, await rn.ask("check the disk")

    rn, res = asyncio.run(go())
    assert fake.runs() == []
    assert items(res) == [("task_id", "c1"), ("error", "could not start")]
    (rec,) = rn.records()
    assert list(rec) == ["task_id", "asked_in", "task", "resume", "t_start", "runner", "model", "error_detail", "result", "elapsed_s"]
    assert rec["error_detail"] == f"FileNotFoundError: [Errno 2] No such file or directory: '{gone_dir}'"
    assert rec["model"] == HAIKU and rn.task("c1")["status"] == "failed"


def test_a_hermes_that_cannot_start_says_could_not_start_and_does_not_escalate(hermes, env, monkeypatch):
    """the program found when the plugin was loaded is gone since: `nice` starts and fails to run it (exit 127),
    so the task says could not start; no model was asked, so nothing is spent on a second run and the record
    names none of the escalation's keys. nice's message is logged, uncut."""
    fake = hermes(run(stdout=hermes_stream("unused")))
    rn = Runner(env, fake)
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}/bin")                    # `nice` only
    monkeypatch.setenv("LC_ALL", "C")
    assert shutil.which("hermes") is None                            # neither the real one nor the refusing stand-in
    missing = str(env / "gone" / "hermes")
    rn.r.bin = missing

    async def go():
        return rn, await rn.ask("check the disk")

    rn, res = asyncio.run(go())
    assert rn.r.bin == missing and not Path(missing).exists()
    assert items(res) == [("task_id", "c1"), ("error", "could not start")]
    (rec,) = rn.records()
    assert (rec["rc"], rec["model"]) == (127, HAIKU)
    assert "escalated_from" not in rec and "escalate_reason" not in rec
    assert missing in rec["error_detail"] and NOT_FOUND.search(rec["error_detail"])
    assert rn.task("c1")["status"] == "failed"


# ------------------------------------------------------------------ the session's wiring, reset_chat
def test_a_follow_up_resumes_and_after_reset_chat_the_next_handoff_starts_a_new_hermes_session(hermes, env):
    """Task 15D: resume is keyed by the conversation, as Claude Code's is, so reset_chat (which forgets the
    conversation that ended) makes the next hand-off a new Hermes session; before it, a follow-up resumes"""
    fake = hermes(run(stdout=hermes_stream("The disk is fine.", session_id="h-1")),
                  run(stdout=hermes_stream("The memory is fine.", session_id="h-1")),
                  run(stdout=hermes_stream("The cpu is fine.", session_id="h-2")))

    load_agent(env)

    async def go():
        lv = Live(env / "session", trusted=True)
        assert type(runner_of(lv)) is agent_module().HermesTasks
        assert runner_of(lv).bin == str(fake.bin) and runner_of(lv).cwd == str(env)
        for n, task in enumerate(("check the disk", "and the memory?"), 1):
            await lv.s._run_tool(CALL, "claude_code", {"task": task})
            assert await eventually(lambda: tasks_of(lv)[f"c{n}"]["status"] != "running")
        lv.s.reset_due = ""; lv.s._do_reset()                        # what a confirmed reset_chat does when its reply ends
        kept = ids(runner_of(lv))
        await lv.s._run_tool(CALL, "claude_code", {"task": "and the cpu?"})
        assert await eventually(lambda: tasks_of(lv)["c3"]["status"] != "running")
        after = ids(runner_of(lv))
        await lv.s.close()
        return lv, kept, after

    lv, kept, after = asyncio.run(go())
    runs = fake.ran(3)
    assert "--resume" not in runs[0]["argv"] and runs[1]["argv"][-2:] == ["--resume", "h-1"]
    assert "--resume" not in runs[2]["argv"]
    assert kept == {} and after == {(lv.s.session_key + "#1", HAIKU): "h-2"}
    done = [e for e in lv.types("tool") if e["turn"] is None]
    assert [items(e["result"]) for e in done] == [[("task_id", "c1"), ("answer", "The disk is fine.")],
                                                  [("task_id", "c2"), ("answer", "The memory is fine.")],
                                                  [("task_id", "c3"), ("answer", "The cpu is fine.")]]
    assert (env / "data" / "hermes" / "claude_tasks.jsonl").exists()   # the plugin's data folder


def test_the_end_of_a_session_drops_its_hermes_sessions_and_keeps_the_others(hermes, env):
    """a session's close forgets its key: the per-model Hermes sessions of each of its conversations go, another
    live session's stay (a key that only starts with this one's is another's)"""
    hermes(run(stdout=hermes_stream("The disk is fine.", session_id="h-1")))
    load_agent(env)

    async def go():
        lv = Live(env / "session", trusted=True)
        runner = runner_of(lv)
        runner.sessions[("another-session#0", HAIKU)] = ("h-other", ())
        runner.sessions[(lv.s.session_key + "x#0", HAIKU)] = ("h-longer", ())
        await lv.s._run_tool(CALL, "claude_code", {"task": "check the disk"})
        assert await eventually(lambda: tasks_of(lv)["c1"]["status"] != "running")
        before = ids(runner)
        await lv.s.close()
        return lv, before, ids(runner)

    lv, before, after = asyncio.run(go())
    others = {("another-session#0", HAIKU): "h-other", (lv.s.session_key + "x#0", HAIKU): "h-longer"}
    assert before == {**others, (lv.s.session_key + "#0", HAIKU): "h-1"}
    assert after == others


@pytest.mark.parametrize("task,setting,model", [("check the disk", "", "haiku, then sonnet"),
                                                ("ask opus to check the disk", "", OPUS),
                                                ("check the disk", SONNET, SONNET)], ids=["default", "named", "setting"])
def test_a_running_task_in_task_status_the_drawer_and_live_status_then_cancelled(hermes, env, task, setting, model):
    """the drawer row's model while it runs: the named model, else the agent_model setting, else "haiku, then sonnet"
    (the agent's job.show; drawer.snapshot() would also read the GPU, so the test reads its handoffs part)"""
    fake = hermes(run(stdout=hermes_stream("late"), hold=True))
    load_agent(env, agent_model=setting)

    async def go():
        lv = Live(env / "session", trusted=True)
        drawer.attach(lv.s)
        tool = lv.s._run_tool
        assert await tool(CALL, "claude_code", {"task": task}) == {"task_id": "c1"}
        assert await eventually(lambda: fake.runs(), 20)
        seen = (await tool(CALL, "task_status", {}), drawer._handoffs(), lv.s.live_status()["tasks_running"])
        cancels = [await tool(CALL, "cancel_task", {"task_id": t}) for t in ("c1", "c1", "c9")]
        (r,) = fake.ran(1)
        killed = await gone(r["pid"], r["kid"], timeout=20)
        assert await eventually(lambda: logged(lv, "c1"), 20)
        after = (await tool(CALL, "task_status", {"task_id": "c1"}), drawer._handoffs(), list(lv.s.async_pending))
        await lv.s.close()
        return lv, seen, cancels, r, killed, after

    lv, (status, rows, running), cancels, r, killed, after = asyncio.run(go())
    (row,) = status["tasks"]
    assert list(row) == ["task_id", "kind", "status", "elapsed_s", "session"] and type(row["elapsed_s"]) is int
    assert (row["task_id"], row["kind"], row["status"], row["session"]) == ("c1", "claude_code", "running", "")
    (drawer_row,) = rows
    assert list(drawer_row) == ["task_id", "kind", "model", "age_s", "status", "open"] and type(drawer_row["age_s"]) is int
    assert drawer_row["open"] == ""  # this fake names no session before its turn ends
    assert (drawer_row["task_id"], drawer_row["kind"], drawer_row["model"]) == ("c1", "claude_code", model)
    assert len(running) == 1 and re.fullmatch(r"claude_code:c1 \d+s", running[0])
    assert cancels == [{"ok": True}, {"error": "already done"}, {"error": "not found"}]
    assert killed and fake.terminated(r["pid"])
    assert [e for e in lv.types("tool") if e["turn"] is None] == []
    status_after, rows_after, pending = after
    assert [(t["task_id"], t["status"]) for t in status_after["tasks"]] == [("c1", "cancelled")]
    assert rows_after == [] and pending == []


def test_only_the_access_key_gives_a_session_the_hermes_handoff(hermes, env, monkeypatch):
    """server.micro_cfg with the plugin's agent on: only the right ?ck= gives claude_code, run by HermesTasks; the old
    --claude and --claude-cwd are accepted and no longer read (the start-up notice names them), so Hermes works in the
    folder agent_cwd names (here empty: its own folder)"""
    from speakrail.harness import server
    hermes(run(stdout=hermes_stream("Done.")))
    load_agent(env, agent_cwd="")
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    server_args(monkeypatch, "--claude", "--claude-cwd", str(env))

    def micro(q):
        return server.micro_cfg(q, SimpleNamespace(silence_ms=1000))

    async def go(on):
        lv = Live(env / "session", **{f.name: getattr(on, f.name) for f in dataclasses.fields(on) if f.name != "bias"})
        try:
            ran = runner_of(lv)
            return (type(ran).__name__ if ran else None, ran.cwd if ran else None,
                    "declaration:claude_code{" in lv.s.ctx.render())
        finally:
            await lv.s.close()

    made = [asyncio.run(go(micro(q))) for q in ({}, {"ck": "wrong"}, {"ck": "right-key"})]
    assert made == [(None, None, False)] * 2 + [("HermesTasks", str(env / "data" / "hermes" / "work"), True)]


def test_the_session_sends_the_last_30_lines_of_the_conversation(hermes, env):
    """_task_tool passes "\\n".join(hist[-30:]) (session.py:1510): the 31st-oldest line never reaches the agent, and a
    model named in the recent conversation picks the model"""
    fake = hermes(run(stdout=hermes_stream("Done.")))
    lines = [f"User: line {i}" for i in range(34)] + ["User: ask sonnet about it"]

    load_agent(env)

    async def go():
        lv = Live(env / "session", trusted=True)
        assert runner_of(lv).bin == str(fake.bin)
        lv.s.hist = list(lines)
        await lv.s._run_tool(CALL, "claude_code", {"task": "check the disk", "context": "the big one"})
        assert await eventually(lambda: tasks_of(lv)["c1"]["status"] != "running")
        await lv.s.close()

    asyncio.run(go())
    (r,) = fake.ran(1)
    assert r["stdin"] == VOICE_SYS + "\n\ncheck the disk\n\nContext: the big one" + CONV_HEAD + "\n".join(lines[5:])
    assert r["argv"] == argv(fake, SONNET)                         # named in the conversation: final, no ESCALATE_SYS


@pytest.mark.parametrize("filler,model", [(278, OPUS), (300, HAIKU)], ids=["within-300", "beyond-300"])
def test_a_model_named_in_the_conversation_counts_only_in_its_last_300_characters(hermes, env, filler, model):
    fake = hermes(run(stdout=hermes_stream("Done.")))
    conversation = "user: ask opus please\n" + "x" * filler                # 22 + filler characters

    async def go():
        await Runner(env, fake).ask("check the disk", conversation=conversation)

    asyncio.run(go())
    (r,) = fake.ran(1)
    assert r["argv"] == argv(fake, model)
    assert (ESCALATE_SYS in r["stdin"]) is (model == HAIKU)

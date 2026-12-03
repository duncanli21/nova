"""The plugin as core meets it: its tools, its three prompt facts, what happens when a conversation
ends, the drawer's Memory panel and its forget action. Moved and rewritten from the tests of the old
core modules (nova_core/tests/test_memory_v2.py, test_generic_house.py, test_drawer.py,
tests/test_plugins_session.py)."""

import asyncio
import json
import logging
import time
from pathlib import Path

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import FakeContext, call_action, call_tool

TOOLS = ["remember", "recall", "forget", "recall_conversations"]
GOOD_DIGEST = json.dumps({"topics": ["tea"], "open_loops": [], "summary": "Talked about tea."})
GOOD_OPS = '{"ops": [{"op": "add", "text": "Likes tea in the evening"}]}'
TURNS = ["User: a", "Assistant: b", "User: c", "Assistant: d", "User: e"]


def run(coro):
    return asyncio.run(coro)


def tool(M, name, **args):
    return run(call_tool(M.plugin, name, M.ctx, **args))


def prompt_facts(M, **state):
    ctx = FakeContext.for_plugin(M.plugin_folder, data_dir=M.data, **state)
    return [fn(ctx) for fn in M.plugin.prompt_facts]


# ------------------------------------------------------------------ tools
def test_tools_in_order_with_the_old_flags(memory):
    M = memory()
    assert list(M.plugin.tools) == TOOLS
    assert [M.plugin.tools[n].stateful for n in TOOLS] == [True, False, True, False]
    assert all(M.plugin.tools[n].timeout_s for n in TOOLS)


def test_memory_tools_work_for_anyone(memory):
    M = memory()
    M.store.add("Sam plays the cello")
    M.store.add("Alex likes tea")
    assert tool(M, "remember", fact="Likes the window seat")["saved"]
    assert tool(M, "recall", query="tea")["count"] == 1
    assert tool(M, "recall", query="cello")["count"] == 1


def test_remember_and_forget_results(memory):
    M = memory()
    assert tool(M, "remember", fact="Sam's room is the one next to the garage", importance="x")[
        "saved"
    ]
    assert tool(M, "remember", fact="password is hunter22")["saved"] is False
    r = tool(M, "remember", fact="I'm allergic to peanuts")
    assert r["saved"] is True and "question" not in str(r).lower()
    assert M.facts.search(M.store, "peanuts") == ["I'm allergic to peanuts"]
    assert tool(M, "forget", fact="peanuts") == {"forgot": "I'm allergic to peanuts"}


def test_removed_args_are_ignored_not_errors(memory):
    M = memory()
    r = tool(M, "remember", fact="Sam likes oat milk", person="sam", speaker="alex")
    assert r.get("saved") is True and "error" not in r
    assert tool(M, "recall", query="oat", speaker="alex")["count"] == 1
    assert tool(M, "forget", fact="oat milk", speaker="alex").get("forgot")


def test_there_is_no_speaker_tool_and_no_person_argument(memory):
    M = memory()
    assert "set_speaker" not in M.plugin.tools
    assert "person" not in str(M.plugin.tools["remember"].spec["args"])


def test_recall_conversations_tool(memory):
    M = memory()
    M.store.add_digest("b", "alex", "trip", "", "Alex planned a trip to Lisbon.", 3)
    assert tool(M, "recall_conversations", query="trip")["count"] == 1


# ------------------------------------------------------------------ prompt facts
def test_the_three_facts_come_in_the_old_order_and_say_nothing_when_empty(memory):
    M = memory()
    assert [fn.__name__ for fn in M.plugin.prompt_facts] == [
        "facts_block",
        "digests_block",
        "continuity_fact",
    ]
    assert [fn(M.ctx) for fn in M.plugin.prompt_facts] == [None, None, None]


def test_prompt_has_memory_digest_and_tail(memory):
    M = memory()
    M.store.add("Alex keeps a tidy desk")
    M.store.add_digest("d", "household", "", "", "Robin asked about the garden.", 3)
    M.continuity.save(
        ["User: hi", "Assistant: hello"], M.service.tail_path, M.service.log, now=time.time() - 60
    )
    facts, digests, tail = (fn(M.ctx) for fn in M.plugin.prompt_facts)
    assert facts.startswith("What you remember about the household") and "tidy desk" in facts
    # the tail shows, so a digest made since it started is left out: it is the same conversation
    assert digests is None
    assert "ended 1 minute ago" in tail and "User: hi" in tail


def test_digests_show_when_the_tail_does_not(memory):
    M = memory()
    M.store.add_digest("d", "household", "", "", "Robin asked about the garden.", 3)
    facts, digests, tail = (fn(M.ctx) for fn in M.plugin.prompt_facts)
    assert facts is None and tail is None
    assert digests.startswith("Recent conversations, newest first")
    assert "Robin asked about the garden." in digests


@pytest.mark.parametrize("state", [{"resets": 1}, {"summarised": True}])
def test_a_wiped_or_summarised_conversation_shows_no_tail_and_keeps_the_digests(memory, state):
    M = memory(**state)
    M.store.add_digest(
        "d", "household", "", "", "Robin asked about the garden.", 3, created=time.time() - 30
    )
    M.continuity.save(["User: hi", "Assistant: hello"], M.service.tail_path, M.service.log)
    facts, digests, tail = (fn(M.ctx) for fn in M.plugin.prompt_facts)
    assert tail is None and "Robin asked about the garden." in digests


def test_the_window_is_worked_out_once_per_prompt(memory, monkeypatch):
    M = memory()
    reads = []
    real = M.continuity.fact
    monkeypatch.setattr(M.continuity, "fact", lambda *a, **k: reads.append(1) or real(*a, **k))
    M.continuity.save(["User: hi", "Assistant: hello"], M.service.tail_path, M.service.log)
    [fn(M.ctx) for fn in M.plugin.prompt_facts]
    assert len(reads) == 1


def test_digest_block_is_bounded_by_digest_chars(memory):
    M = memory()
    M.store.add_digest("e", "alex", "", "", "x" * 300, 3)
    assert len(M.plugin.prompt_facts[1](M.ctx)) <= 700


def test_a_broken_store_does_not_stop_a_prompt(memory, monkeypatch):
    M = memory()

    def broken():
        raise OSError("disk full")

    monkeypatch.setattr(M.store, "connect", broken)
    with pytest.raises(OSError):  # the runtime catches this and leaves the fact out
        M.plugin.prompt_facts[0](M.ctx)


def test_a_max_chars_that_could_overflow_a_prompt_fact_is_refused(memory):
    M = memory()
    (check,) = M.plugin.checks
    assert check(M.ctx) is None
    with pytest.raises(PluginError, match="max_chars is too large"):
        memory(config={"max_chars": 4000})


def test_a_digest_chars_that_could_overflow_a_prompt_fact_is_refused(memory):
    memory(config={"digest_chars": 4000})
    with pytest.raises(PluginError, match="digest_chars is too large"):
        memory(config={"digest_chars": 4001})


# ------------------------------------------------------------------ the end of a conversation
def end(M, transcript=TURNS, app=None, **ctx_fields):
    """session_end the way core emits it, after server_start with `app` (None: it never ran)"""
    ctx = FakeContext.for_plugin(
        M.plugin_folder,
        data_dir=M.data,
        config=M.config,
        session_id="sess-1",
        transcript_lines=transcript[-12:],
        **ctx_fields,
    )
    module = M.module
    module._shared.pop("app", None)
    if app is not None:
        module._shared["app"] = app
    handler = M.plugin.events["session_end"][0]
    handler(ctx, transcript)
    return ctx


async def settle(app):
    await asyncio.gather(*app.spawned, return_exceptions=True)


def test_session_end_saves_the_tail_from_the_last_twelve_lines(memory):
    M = memory()
    lines = [f"User: line {i}" for i in range(20)]
    end(M, lines)
    saved = json.loads(Path(M.service.tail_path).read_text())
    assert saved["lines"] == lines[-12:]


def test_session_end_with_continuity_off_saves_nothing(memory):
    M = memory(config={"continuity_min": 0.0})
    end(M)
    assert not (M.data / "last_session.json").exists()


def test_with_auto_off_nothing_is_asked(memory, helper):
    M = memory(slots={})
    h = helper(GOOD_DIGEST)
    app = FakeContext.for_plugin(M.plugin_folder, data_dir=M.data, slots={"helper": h})

    async def go():
        end(M, app=app)
        await settle(app)

    run(go())
    assert h.calls == [] and app.spawned == []


def test_with_auto_on_the_digest_and_the_extraction_are_spawned_and_ask_the_helper(memory, helper):
    M = memory(config={"auto": True})
    h = helper(lambda prompt: GOOD_DIGEST if "digest" in prompt.lower() else GOOD_OPS)
    app = FakeContext.for_plugin(M.plugin_folder, data_dir=M.data, slots={"helper": h})

    async def go():
        end(M, app=app)
        assert len(app.spawned) == 2
        await settle(app)

    run(go())
    assert sorted(limit for _, limit in h.calls) == [90, 120]
    assert [r["summary"] for r in M.store.digests()] == ["Talked about tea."]
    assert M.facts.fact_texts(M.store) == ["Likes tea in the evening"]
    assert M.store.digests()[0]["session"] == "sess-1"


def test_the_jobs_take_the_handlers_transcript_and_need_their_turn_counts(memory, helper):
    M = memory(config={"auto": True})
    h = helper(GOOD_DIGEST)
    app = FakeContext.for_plugin(M.plugin_folder, data_dir=M.data, slots={"helper": h})
    two = ["(Earlier part of the conversation, summarised: x)", "User: a", "User: b"]

    async def go():
        end(M, two, app=app)
        await settle(app)

    run(go())
    assert len(h.calls) == 1 and "summarised: x" in h.calls[0][0]  # a digest only: two user turns


def test_with_no_server_start_nothing_is_scheduled_and_one_line_is_logged(memory, caplog):
    M = memory(config={"auto": True})
    with caplog.at_level(logging.WARNING):
        end(M, app=None)
    assert [r.getMessage() for r in caplog.records] == [
        "no server start was seen: nothing was scheduled"
    ]
    assert (M.data / "last_session.json").exists()  # the tail is still saved


@pytest.mark.parametrize("mode", ["no helper", "none", "junk", "raises", "hangs"])
def test_a_helper_that_gives_nothing_writes_nothing_and_logs_a_line(
    memory, helper, caplog, mode, monkeypatch
):
    M = memory(config={"auto": True})
    monkeypatch.setattr(M.module, "HELPER_MARGIN_S", 0.05)
    monkeypatch.setattr(M.digests, "DIGEST_LIMIT_S", 0.05)
    monkeypatch.setattr(M.facts, "EXTRACT_LIMIT_S", 0.05)
    answers = {
        "none": None,
        "junk": "not json at all",
        "raises": RuntimeError("boom"),
        "hangs": helper.HANG,
    }
    slots = {} if mode == "no helper" else {"helper": helper(answers[mode])}
    app = FakeContext.for_plugin(M.plugin_folder, data_dir=M.data, slots=slots)

    async def go():
        end(M, app=app)
        await settle(app)

    with caplog.at_level(logging.WARNING):
        run(go())
    assert M.store.digests() == [] and M.facts.fact_texts(M.store) == []
    assert caplog.records, "a failed job leaves one line"
    assert all("boom" not in r.getMessage() for r in caplog.records), "no text of the failure"
    if mode == "junk":
        logged = [r.getMessage() for r in caplog.records]
        assert "the extraction of sess-1: unreadable answer" in logged


def test_two_extractions_never_run_at_once(memory, helper):
    M = memory(config={"auto": True})
    running, most = [0], [0]

    async def slow(prompt, limit_s):
        if "digest" in prompt.lower():
            return GOOD_DIGEST
        running[0] += 1
        most[0] = max(most[0], running[0])
        await asyncio.sleep(0.05)
        running[0] -= 1
        return GOOD_OPS

    class Slow:
        ask = staticmethod(slow)

    app = FakeContext.for_plugin(M.plugin_folder, data_dir=M.data, slots={"helper": Slow()})

    async def go():
        end(M, app=app)
        end(M, app=app)
        await settle(app)

    run(go())
    assert most[0] == 1


# ------------------------------------------------------------------ the drawer's Memory panel
def rows(M):
    return M.plugin.panels["Memory"](M.ctx)


def test_one_panel_with_one_forget_action(memory):
    M = memory()
    assert list(M.plugin.panels) == ["Memory"] and list(M.plugin.actions) == ["forget"]
    forget = M.plugin.actions["forget"]
    assert (forget.label, forget.confirm) == ("Forget", "Forget this?")


def test_rows_are_the_facts_newest_first(memory):
    M = memory()
    M.facts.add_fact(M.store, "Alex owns a test bicycle", category="home")
    M.facts.add_fact(M.store, "Robin likes plum jam")
    got = rows(M)
    assert [r["text"] for r in got] == ["Robin likes plum jam", "Alex owns a test bicycle"]
    assert [r["detail"] for r in got] == ["", "home"]
    assert all(r["actions"] == ["forget"] and isinstance(r["id"], str) for r in got)
    assert rows(memory()) == got


def forget_row(M, row_id):
    return run(call_action(M.plugin, "forget", M.ctx, row_id))


def test_forget_goes_through_the_exact_removal_and_is_audited_as_the_drawer(memory):
    M = memory()
    M.facts.add_fact(M.store, "Alex owns a test bicycle")
    M.facts.add_fact(M.store, "Robin likes plum jam")
    by_text = {r["text"]: r["id"] for r in rows(M)}
    assert forget_row(M, by_text["Alex owns a test bicycle"]) == {
        "forgot": "Alex owns a test bicycle"
    }
    assert M.facts.fact_texts(M.store) == ["Robin likes plum jam"]
    last = json.loads(Path(M.store.log_path).read_text().splitlines()[-1])
    assert last["remove"] == ["Alex owns a test bicycle"]
    assert (last["source"], last["session"]) == ("user", "drawer")
    assert forget_row(M, by_text["Alex owns a test bicycle"])["forgot"] is False  # already gone


# The fact added is number 1: Python's int() reads each of the last four as 1, the drawer does not.
@pytest.mark.parametrize(
    "bad", ["1; drop table facts", "", "True", "1.5", " 1 ", "+1", "0_1", "\u0661"]
)
def test_a_row_id_that_is_not_a_number_is_a_fixed_error(memory, bad):
    M = memory()
    M.facts.add_fact(M.store, "Robin likes plum jam")
    assert forget_row(M, bad) == {"error": "id must be a number"}
    assert M.facts.fact_texts(M.store) == ["Robin likes plum jam"]


def test_forget_removes_the_row_pressed_not_the_best_text_match(memory):
    M = memory()
    M.facts.add_fact(M.store, "Alex takes his coffee black")
    M.facts.add_fact(M.store, "Robin takes her coffee with milk")
    by_text = {r["text"]: r["id"] for r in rows(M)}
    forget_row(M, by_text["Robin takes her coffee with milk"])
    assert M.facts.fact_texts(M.store) == ["Alex takes his coffee black"]


def test_forget_removes_a_row_the_fuzzy_match_could_not_find(memory):
    # Every word of this fact is a stop word, so the tool's best-match lookup finds nothing for
    # it; the button works from the row's id and must still remove exactly that fact.
    M = memory()
    M.facts.add_fact(M.store, "he is who he is")
    assert M.facts.remove_best(M.store, "he is who he is") == {
        "forgot": False,
        "reason": "nothing matching",
    }
    (row,) = rows(M)
    assert forget_row(M, row["id"]) == {"forgot": "he is who he is"}
    assert M.facts.fact_texts(M.store) == []

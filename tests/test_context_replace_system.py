"""`P.Context.replace_system` swaps the system turn in place: the conversation after it keeps its
chunks, calls and targets, all moved by the length difference, so the ids equal a fresh build of
the same conversation with the new text."""

from speakrail.harness import protocol as P

OLD = "You are Juno, the household voice assistant."
NEW = "You are Juno, the household voice assistant, and tonight you are a noir detective."
TOOLS = [P.tool_declaration("noop", {"description": "Does nothing.", "args": {}})]


def conversation(system):
    c = P.Context()
    c.start(system, TOOLS)
    c.word("hello")
    c.word("there")
    c.input_token("<complete>")
    c.call(P.SPEAK, "idle")
    c.reply_text("hi there", loss=False)
    c.reply_tool("noop", {}, {"ok": True}, loss=False)
    c.reply_text("done", loss=False)
    c.end_reply(loss=False)
    c.word("again")
    c.input_token("<complete>")
    c.call(P.LISTEN, "idle")
    return c


def test_replacing_the_system_turn_equals_a_fresh_build_with_the_new_text():
    old = conversation(OLD)
    old.replace_system(NEW, TOOLS)
    fresh = conversation(NEW)
    assert old.spans == fresh.spans
    assert old.calls == fresh.calls
    assert old.targets == fresh.targets
    assert old.ids == fresh.ids
    assert old.spans[0][2] == "system"
    assert "noir detective" in P.decode(old.ids[old.spans[0][0] : old.spans[0][1]])

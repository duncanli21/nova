"""The jobs and blocks: extraction against the current facts, conversation digests and their
prompt block, the saved tail. `ask(prompt, limit_s)` is faked. Moved from
nova_core/tests/test_memory_v2.py, test_memory_hermes.py, test_generic_house.py and
test_places_continuity.py."""

import asyncio
import json
import time

NAME = "Juno"
HIST = [
    "User: I need to plan a trip to Lisbon",
    "Assistant: Sure, when?",
    "User: In March, remind me to book flights",
    "Assistant: Will do.",
]
GOOD = json.dumps(
    {
        "topics": ["trip planning", "Lisbon"],
        "open_loops": ["book flights"],
        "summary": "Talked about a March trip to Lisbon. A reminder to book flights was promised.",
    }
)


def run(coro):
    return asyncio.run(coro)


def asker(answer, calls=None):
    async def ask(prompt, limit_s):
        if calls is not None:
            calls.append((prompt, limit_s))
        return answer

    return ask


def extract(M, answer, hist, session="", calls=None):
    return run(M.facts.extract(M.store, asker(answer, calls), hist, session, name=NAME))


def digest(M, answer, hist, session="", calls=None, min_turns=2):
    return run(
        M.digests.create(
            M.store, asker(answer, calls), hist, session, name=NAME, min_turns=min_turns
        )
    )


# ------------------------------------------------------------------ extraction
def test_extraction_ops_update_supersede_add_without_duplicates(memory):
    M = memory()
    S = M.store
    a = S.add("Alex works at a bakery")["id"]
    b = S.add("Alex owns a red bike")["id"]
    pin = S.add("Alex never eats nuts", importance=3)["id"]
    calls = []
    ops = {
        "ops": [
            {"op": "update", "id": a, "text": "Alex works at a bakery downtown"},
            {"op": "supersede", "id": b, "text": "Alex owns a blue bike"},
            {"op": "add", "text": "Alex works at a bakery downtown"},  # duplicate of the update
            {
                "op": "add",
                "text": "Robin has a rabbit called Pip",
                "category": "home",
                "importance": 3,
            },
            {"op": "supersede", "id": pin, "text": "Alex eats nuts"},  # pinned: untouchable
            {"op": "update", "id": 9999, "text": "ghost"},
            {"op": "add", "text": "my password is abc"},
            {"op": "bogus"},
        ]
    }
    r = extract(M, json.dumps(ops), ["User: a", "Assistant: b", "User: c"], "s1", calls)
    assert r["update"] == ["Alex works at a bakery downtown", "Alex owns a blue bike"]
    assert r["add"] == ["Robin has a rabbit called Pip"]
    assert sorted(M.facts.fact_texts(S)) == sorted(
        [
            "Alex works at a bakery downtown",
            "Alex owns a blue bike",
            "Alex never eats nuts",
            "Robin has a rabbit called Pip",
        ]
    )
    prompt = calls[0][0]
    assert f"[{a}] Alex works at a bakery" in prompt and "Who was talking" not in prompt
    assert calls[0][1] == M.facts.EXTRACT_LIMIT_S == 120
    c = S.connect()
    rabbit = c.execute("SELECT * FROM facts WHERE text LIKE '%rabbit%'").fetchone()
    c.close()
    assert (rabbit["source"], rabbit["importance"], rabbit["speaker"]) == ("auto", 2, "")
    before = M.facts.fact_texts(S)
    extract(M, json.dumps(ops), ["x"], "s2")
    assert sorted(M.facts.fact_texts(S)) == sorted(before), "the same ops again change nothing"
    assert "error" in extract(M, None, ["x"])
    junk = extract(M, "not json", ["x"])
    assert junk["add"] == [] and junk["unreadable"] is True


def test_extract_applies_adds_and_exact_removes(memory):
    M = memory()
    M.facts.add_fact(M.store, "Alex lives in Paris")
    answer = '{"add": ["Alex lives in Rome"], "remove": ["Alex lives in Paris"]}'
    r = extract(M, answer, ["User: I moved to Rome"], "s1")
    assert r["add"] == ["Alex lives in Rome"] and r["remove"] == ["Alex lives in Paris"]
    assert M.facts.fact_texts(M.store) == ["Alex lives in Rome"]
    assert "error" in extract(M, None, ["User: x"])


def test_parse_result_and_turn_count(memory):
    F = memory().facts
    text = 'noise {"add": ["Alex likes tea", 3], "remove": ["x"]} tail'
    assert F.parse_result(text) == (["Alex likes tea", "3"], ["x"])
    assert F.parse_result("no json here") == ([], []) and F.parse_result("{broken") == ([], [])
    assert F.user_turns(["User: hi", "Assistant: hello", "User: yo"]) == 2


def test_extraction_prompt_has_no_speaker(memory):
    P = memory().facts.PROMPT
    assert "{speaker}" not in P and "Who was talking" not in P and "alex|robin" not in P
    assert "as said" in P


def test_extraction_adds_house_facts(memory):
    M = memory()
    calls = []
    answer = '{"ops": [{"op": "add", "text": "Likes tea in the evening"}]}'
    r = extract(M, answer, ["User: a", "Assistant: b", "User: c"], "s1", calls)
    assert r["add"] == ["Likes tea in the evening"] and "Who was talking" not in calls[0][0]


# ------------------------------------------------------------------ digests
def test_digest_created_and_skipped_when_short(memory):
    M = memory()
    calls = []
    assert digest(M, GOOD, HIST[:2], "s0", calls) == {"skipped": "too short"} and not calls
    r = digest(M, GOOD, HIST, "s1", calls)
    prompt = calls[0][0]
    assert r["id"] and "Who was talking" not in prompt and "speaker" not in prompt.lower()
    assert "nobody is identified" in prompt and "Lisbon" in prompt
    assert calls[0][1] == M.digests.DIGEST_LIMIT_S == 90
    row = M.store.digests()[0]
    assert (row["person"], row["user_turns"], row["topics"], row["open_loops"]) == (
        "household",
        2,
        "trip planning; Lisbon",
        "book flights",
    )
    assert "error" in digest(M, None, HIST, "s2") and len(M.store.digests()) == 1
    assert digest(M, "{no", HIST, "s3")["error"] == "unreadable answer"
    digest(M, json.dumps({"summary": "x " * 400, "topics": "bad"}), HIST, "s4")
    assert len(M.store.digests()[0]["summary"]) <= 400


def test_digest_block_budget_window_and_order(memory):
    M = memory()
    S, D = M.store, M.digests
    now = time.time()
    S.add_digest(
        "old", "alex", "", "", "Ancient history five days ago.", 3, created=now - 5 * 86400
    )
    S.add_digest(
        "a",
        "robin",
        "",
        "water the plants",
        "Robin and the assistant planned the week.",
        3,
        created=now - 2 * 86400,
    )
    S.add_digest(
        "b", "alex", "", "", "Alex asked about the weather and a bike ride.", 3, created=now - 3600
    )
    b = D.block(S, days=3.0, chars=700)
    assert "Ancient" not in b and b.index("bike ride") < b.index("planned the week")
    assert "Open: water the plants." in b and "Robin" in b and len(b) <= 700
    for i in range(10):
        S.add_digest(
            f"n{i}", "alex", "", "", f"Digest number {i} " + "word " * 40, 3, created=now - 100 + i
        )
    b = D.block(S, days=3.0, chars=300)
    assert len(b) <= 300 and "Digest number 9" in b and "Ancient" not in b
    b = D.block(S, days=3.0, chars=160)
    assert len(b) <= 160 and "Digest number 9" in b  # the newest alone is cut to fit
    assert D.block(S, days=0, chars=700) == ""


def test_digest_block_empty_store_and_exclude_recent(memory):
    M = memory()
    assert M.digests.block(M.store, days=3.0, chars=700) == ""
    M.store.add_digest("x", "alex", "", "", "Only digest.", 3)
    assert "Only digest." in M.digests.block(M.store, days=3.0, chars=700)
    assert M.digests.block(M.store, days=3.0, chars=700, exclude_after=time.time() - 60) == ""


def test_recall_conversations(memory):
    M = memory()
    S, recall = M.store, M.digests.recall
    now = time.time()
    S.add_digest(
        "a",
        "sam",
        "bike repair; tyres",
        "",
        "Sam wanted help fixing a bike tyre.",
        3,
        created=now - 6 * 86400,
    )
    S.add_digest("b", "alex", "trip", "", "Alex planned a trip to Lisbon.", 3, created=now - 3600)
    r = recall(S, "bike tyres")
    assert r["count"] == 1 and r["conversations"][0].get("who") is None
    assert "tyre" in r["conversations"][0]["summary"]
    assert recall(S, "bike", days=2)["count"] == 0  # outside the window
    assert recall(S, "", days=2)["conversations"][0]["summary"].startswith("Alex planned")
    assert recall(S, "rockets")["count"] == 0 and recall(S, "trip", days="x")["count"] == 1


def test_digest_has_no_speaker(memory):
    M = memory()
    calls = []
    assert "id" in digest(
        M,
        '{"topics": ["tea"], "open_loops": [], "summary": "Talked about tea."}',
        ["User: a", "Assistant: b", "User: c"],
        "s1",
        calls,
    )
    assert "not known which" not in calls[0][0] and "{who}" not in M.digests.PROMPT
    M.store.add_digest("old", "sam", "", "", "Old digest from Sam.", 3)
    block = M.digests.block(M.store, days=3.0, chars=700)
    assert "Sam" not in block.split("Old digest")[0] and "private to the person" not in block
    assert all("who" not in c for c in M.digests.recall(M.store, "")["conversations"])


# ------------------------------------------------------------------ continuity
def test_continuity_roundtrip_window_and_bad_file(memory, tmp_path):
    M = memory()
    C, log = M.continuity, M.service.log
    p = str(tmp_path / "c.json")
    assert C.save(["Assistant: hi"], p, log) is False  # nothing said by the user: nothing saved
    assert C.save(["User: hello there", "Assistant: hi"], p, log, now=1000.0)
    assert "ended 5 minutes ago" in C.fact(p, 30.0, log, now=1000.0 + 300)
    assert C.fact(p, 30.0, log, now=1000.0 + 31 * 60) is None
    assert C.fact(p, 0.0, log, now=1001.0) is None
    with open(p, "w") as f:
        f.write("garbage")
    assert C.fact(p, 30.0, log) is None
    assert C.fact(str(tmp_path / "missing.json"), 30.0, log) is None


def test_continuity_keeps_the_last_lines_under_the_cap(memory, tmp_path):
    M = memory()
    C, log = M.continuity, M.service.log
    p = str(tmp_path / "l.json")
    assert not C.save(["Assistant: hi"], p, log)
    hist = [f"{'User' if i % 2 == 0 else 'Assistant'}: line {i} " + "x" * 80 for i in range(20)]
    assert C.save(hist, p, log, now=1000.0)
    f = C.fact(p, 30.0, log, now=1000.0 + 5 * 60)
    assert "ended 5 minutes ago" in f and "line 19" in f and "line 0 " not in f and len(f) < 900
    assert C.fact(p, 30.0, log, now=1000.0 + 31 * 60) is None

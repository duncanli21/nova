"""The SQLite fact store: FTS and the fuzzy fallback, duplicates, history, the one-time
migration, the generated export, the audit log, two writers at once. Moved from
nova_core/tests/test_memory_v2.py and test_memory_hermes.py."""

import datetime
import hashlib
import json
import logging
import multiprocessing
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

BUSY_WAIT_S = 0.25  # the second writer must have waited at least about this long for the lock


def md_of(M):
    return Path(M.store.md_path)


def log_of(M):
    return Path(M.store.log_path)


def test_facts_are_house_facts_and_digests_recall(memory):
    M = memory()
    S = M.store
    assert (
        S.add("Sam plays the cello")["person"] == "household"
    )  # the column stays, nothing reads it
    S.add("The thermostat stays at 20 degrees")
    S.add("Prefers decaf after noon", person="robin")
    texts = [r["text"] for r in S.search("", 20)]
    assert (
        len(texts) == 3 and "Sam plays the cello" in texts and "Prefers decaf after noon" in texts
    )
    assert [r["text"] for r in S.search("what does Sam play")] == ["Sam plays the cello"]
    assert S.prompt_facts() == [
        "Sam plays the cello",
        "The thermostat stays at 20 degrees",
        "Prefers decaf after noon",
    ]

    now = time.time()
    S.add_digest(
        "a",
        "household",
        "bike repair; tyres",
        "",
        "Someone wanted help fixing a bike tyre.",
        3,
        created=now - 6 * 86400,
    )
    S.add_digest(
        "b", "household", "trip", "", "A trip to Lisbon was planned.", 3, created=now - 3600
    )
    recall = M.digests.recall
    r = recall(S, "bike tyres")
    assert r["count"] == 1 and "who" not in r["conversations"][0]
    assert "tyre" in r["conversations"][0]["summary"]
    assert recall(S, "bike", days=2)["count"] == 0  # outside the window
    assert recall(S, "", days=2)["conversations"][0]["summary"].startswith("A trip")
    assert recall(S, "rockets")["count"] == 0 and recall(S, "trip", days="x")["count"] == 1


def test_fts_recall_and_fuzzy_fallback(memory):
    S = memory().store
    for t in (
        "Alex takes his coffee black",
        "Alex has a dog called Rex",
        "Alex is planning a trip to Japan in spring",
    ):
        assert S.add(t)["saved"]
    assert S.search("what coffee does he drink")[0]["text"].startswith("Alex takes his coffee")
    assert S.search("travelling to japan")[0]["text"].endswith("in spring")  # porter stemming
    assert S.search("cofee")[0]["text"].startswith(
        "Alex takes his coffee"
    )  # typo: the fuzzy fallback
    assert S.search("rockets") == []
    S.search('"; DROP TABLE facts; -- * OR ( NEAR')
    assert len(S.search("")) == 3  # query text can't break the FTS syntax


def test_duplicates_refused_and_pins_raise(memory):
    M = memory()
    first = M.store.add("Alex takes his coffee black")
    again = M.store.add("alex takes his coffee black.", importance=3)
    assert again["saved"] is False and again["reason"] == "already known"
    assert again["id"] == first["id"]
    c = M.store.connect()
    row = c.execute("SELECT importance FROM facts WHERE id=?", (first["id"],)).fetchone()
    c.close()
    assert row[0] == 3 and len(M.facts.fact_texts(M.store)) == 1


def test_supersede_keeps_history_and_forget_never_deletes(memory):
    M = memory()
    S = M.store
    a = S.add("Alex lives in Paris", category="home", importance=3)["id"]
    r = S.supersede(a, "Alex lives in Rome")
    assert r["saved"] and r["replaced"] == "Alex lives in Paris"
    c = S.connect()
    old = c.execute("SELECT * FROM facts WHERE id=?", (a,)).fetchone()
    new = c.execute("SELECT * FROM facts WHERE id=?", (r["id"],)).fetchone()
    assert old["superseded_by"] == r["id"] and new["superseded_by"] is None
    assert (new["person"], new["category"], new["importance"]) == ("household", "home", 3)
    assert M.facts.fact_texts(S) == ["Alex lives in Rome"] and S.search("Paris") == []
    assert S.forget(r["id"]) == {"forgot": "Alex lives in Rome"}
    rows = c.execute("SELECT text, superseded_by FROM facts ORDER BY id").fetchall()
    c.close()
    assert [tuple(x) for x in rows] == [
        ("Alex lives in Paris", r["id"]),
        ("Alex lives in Rome", M.store_mod.FORGOTTEN),
    ]
    assert M.facts.fact_texts(S) == []
    assert S.supersede(a, "x y z w")["reason"] == "no such current fact"  # only current facts


def test_prompt_budget_pinned_first(memory):
    M = memory(config={"max_chars": 300})
    S = M.store
    S.add("Alex's pinned fact about the setup", importance=3)
    c = S.connect()
    for i in range(30):
        c.execute(
            "INSERT INTO facts(text, person, created, updated) VALUES (?, 'alex', ?, ?)",
            (f"Alex filler fact number {i} " + "x" * 20, i, i),
        )
    c.close()
    out = S.prompt_facts()
    assert "Alex's pinned fact about the setup" in out
    assert sum(len(x) + 2 for x in out) <= 300 and len(out) < 31
    block = M.facts.prompt_block(S)
    assert block.startswith("What you remember") and "another" not in block


def _old_files(M):
    md, log = md_of(M), log_of(M)
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(
        "# Long-term memory (old header)\n- Alex owns a test bike\n"
        "Robin likes jam on toast\n\n"
        "Sam plays test drums\n- alex owns a test bike.\n"
    )
    log.write_text(
        "\n".join(
            json.dumps(j)
            for j in (
                {
                    "ts": "2026-10-01T10:00:00-07:00",
                    "source": "auto",
                    "session": "s",
                    "add": ["Robin likes jam on toast"],
                    "remove": [],
                },
                {
                    "ts": "2026-10-02T10:00:00-07:00",
                    "source": "tool",
                    "session": "",
                    "add": [],
                    "remove": ["Alex rides a unicycle"],
                },
                {
                    "ts": "2026-10-03T10:00:00-07:00",
                    "source": "auto-error",
                    "session": "",
                    "add": [],
                    "remove": ["(error)"],
                },
            )
        )
        + "\nnot json\n"
    )
    return md, log


def test_migration_dry_run_backup_idempotent_and_export(memory, tmp_path):
    M = memory()
    S = M.store
    md, log = _old_files(M)
    plan = S.migration_plan()
    assert len(plan["facts"]) == 3 and len(plan["removed"]) == 1
    assert not Path(S.db_path).exists(), "a dry run reads only"
    old_md, old_log = md.read_text(), log.read_text()
    S.connect().close()  # first use migrates
    backups = list(Path(S.db_path).parent.glob("backup-*"))
    assert len(backups) == 1
    assert (backups[0] / md.name).read_text() == old_md
    assert (backups[0] / log.name).read_text() == old_log
    c = S.connect()
    rows = c.execute(
        "SELECT text, person, source, superseded_by, created FROM facts ORDER BY id"
    ).fetchall()
    c.close()
    cur = {r["text"]: r for r in rows if r["superseded_by"] is None}
    assert set(cur) == {"Alex owns a test bike", "Robin likes jam on toast", "Sam plays test drums"}
    jam = cur["Robin likes jam on toast"]
    assert jam["source"] == "auto" and jam["person"] == "household"
    assert datetime.datetime.fromtimestamp(jam["created"]).year == 2026
    forgotten = [r["text"] for r in rows if r["superseded_by"] == M.store_mod.FORGOTTEN]
    assert forgotten == ["Alex rides a unicycle"]  # an earlier removal is history
    text = md.read_text()  # nova-memory.md is now generated
    assert text.startswith("# Juno long-term memory: GENERATED")
    assert "- Robin likes jam on toast" in text and "## " not in text and "old header" not in text
    # idempotent: a fresh process (nothing cached), and the regenerated md as input, add nothing
    for _ in range(2):
        again = M.store_mod.Store(Path(S.db_path).parent, "Juno", logging.getLogger("t"), 1500)
        again.connect().close()
    assert len(M.facts.fact_texts(S)) == 3
    assert len(list(Path(S.db_path).parent.glob("backup-*"))) == 1
    M.facts.add_fact(S, "Alex adds a fact")
    assert "- Alex adds a fact" in md.read_text()  # regenerated on change
    M.facts.remove_best(S, "Alex adds a fact")
    assert "adds a fact" not in md.read_text()


def test_migration_with_nothing_to_migrate_and_refused_lines(memory):
    M = memory()
    S = M.store
    S.connect().close()
    assert not list(Path(S.db_path).parent.glob("backup-*")) and M.facts.fact_texts(S) == []
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(S.db_path + ext):
            os.unlink(S.db_path + ext)
    fresh = M.store_mod.Store(Path(S.db_path).parent, "Juno", logging.getLogger("t"), 1500)
    Path(fresh.md_path).write_text("- the wifi password is hunter22\n- Alex likes tea\n")
    fresh.connect().close()
    assert M.facts.fact_texts(fresh) == ["Alex likes tea"]


def test_audit_log_records_changes(memory):
    M = memory()
    S, F = M.store, M.facts
    F.add_fact(S, "Alex likes tea")
    F.add_fact(S, "Alex likes tea in the evening", replaces="Alex likes tea")
    F.remove_best(S, "Alex likes tea in the evening")
    lines = [json.loads(line) for line in log_of(M).read_text().splitlines()]
    assert [(x["add"], x["remove"]) for x in lines] == [
        (["Alex likes tea"], []),
        (["Alex likes tea in the evening"], ["Alex likes tea"]),
        ([], ["Alex likes tea in the evening"]),
    ]


def uniq(tag, i):
    # letters only: runs of digits are refused as codes
    digest = hashlib.sha1(f"{tag}{i}".encode()).hexdigest()[:16]
    return "h" + "".join(chr(97 + int(c, 16) % 26) for c in digest)


def _writer(folder, tag, n):
    from nova_plugins.memory.store import Store  # a fresh process: its own connections

    store = Store(Path(folder), "Juno", logging.getLogger("writer"), 1500)
    for i in range(n):
        assert store.add(f"Alex owns {uniq(tag, i)} and {uniq(tag + 'x', i)}")["saved"]
        store.add_digest(f"s{tag}{i}", "alex", "t", "", f"digest {tag} {i}", 3)


def test_two_processes_write_concurrently(memory):
    M = memory()
    S = M.store
    S.connect().close()
    ctx = multiprocessing.get_context("fork")
    folder = str(Path(S.db_path).parent)
    ps = [ctx.Process(target=_writer, args=(folder, t, 25)) for t in ("a", "b")]
    for p in ps:
        p.start()
    for i in range(25):  # a third writer, this process
        S.add(f"Alex owns {uniq('m', i)} and {uniq('mx', i)}")
    for p in ps:
        p.join(60)
    assert [p.exitcode for p in ps] == [0, 0]
    c = S.connect()
    assert c.execute("SELECT count(*) FROM facts").fetchone()[0] == 75
    assert c.execute("SELECT count(*) FROM digests").fetchone()[0] == 50
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    hit = c.execute(
        "SELECT count(*) FROM facts_fts WHERE facts_fts MATCH ?", (uniq("a", 7),)
    ).fetchone()[0]
    assert hit == 1
    c.close()
    assert len(log_of(M).read_text().splitlines()) == 75
    S.export()
    assert sum(1 for x in md_of(M).read_text().splitlines() if x.startswith("- ")) == 75


def test_two_connections_in_one_process_interleave(memory):
    S = memory().store
    S.connect().close()
    c1 = sqlite3.connect(S.db_path, isolation_level=None, check_same_thread=False)
    c2 = S.connect()
    c1.execute("BEGIN IMMEDIATE")
    t0 = time.time()
    threading.Timer(0.3, lambda: c1.execute("COMMIT")).start()
    assert S.add("Alex waits for the lock")["saved"]
    assert time.time() - t0 >= BUSY_WAIT_S  # the second writer waits (busy timeout), then succeeds
    c1.close()
    c2.close()


def test_add_recall_forget(memory):
    M = memory()
    S, F = M.store, M.facts
    assert F.add_fact(S, "Alex takes his coffee black")["saved"]
    assert F.add_fact(S, "Alex has a dog called Rex")["saved"]
    assert F.search(S, "what coffee does he drink")[0].startswith("Alex takes his coffee")
    assert F.add_fact(S, "alex takes his coffee black.") == {
        "saved": False,
        "reason": "already known",
        "existing": "Alex takes his coffee black",
    }
    assert F.remove_best(S, "the dog")["forgot"] == "Alex has a dog called Rex"
    assert F.remove_best(S, "something unrelated about rockets") == {
        "forgot": False,
        "reason": "nothing matching",
    }
    assert F.fact_texts(S) == ["Alex takes his coffee black"]
    assert len(log_of(M).read_text().splitlines()) == 3  # add, add, remove audited


@pytest.mark.parametrize(
    "bad",
    [
        "Alex's wifi password is hunter2",
        "his api key is abc",
        "card 4111 1111 1111 1111",
        "",
    ],
)
def test_secrets_and_numbers_refused(memory, bad):
    M = memory()
    assert M.facts.add_fact(M.store, bad)["saved"] is False
    assert M.facts.fact_texts(M.store) == []


def test_remember_replaces_and_tool_results(memory):
    M = memory()
    S, F = M.store, M.facts
    F.add_fact(S, "Alex lives in Paris")
    r = F.add_fact(S, "Alex lives in Rome now", replaces="Alex lives in Paris")
    assert r["saved"] and r["replaced"] == "Alex lives in Paris"
    assert F.fact_texts(S) == ["Alex lives in Rome now"]


def test_old_person_rows_still_recall(memory):
    M = memory()
    S, F = M.store, M.facts
    S.add("Prefers decaf after noon", person="robin")
    S.add("Likes the window seat", person="alex")
    assert sorted(F.search(S, "")) == ["Likes the window seat", "Prefers decaf after noon"]
    assert F.prompt_block(S).count(";") == 1  # both in the prompt, whoever is talking
    assert F.remove_best(S, "window seat").get("forgot") == "Likes the window seat"
    assert F.search(S, "") == ["Prefers decaf after noon"]

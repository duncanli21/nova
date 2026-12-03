"""Nova's memory store: one SQLite file (WAL) with the facts and the conversation digests, safe for
two processes.

  facts    id, text, person (legacy, unused: every fact is a house fact), category, importance 1-3
           (3 = pinned), created, updated, source (user | auto), speaker (legacy, unused),
           superseded_by (NULL = current; an id = replaced by that fact; -1 = forgotten), expires.
           Nothing is ever deleted: an update or a forget only marks the old row, the history stays.
  digests  one per finished conversation: when, who, topics, open loops, a short summary.
  *_fts    FTS5 indexes (keyword recall; no embeddings, no GPU).

Every write is one short SQLite transaction (no whole-file read-modify-write), so a second process
or session can write at the same time; the busy timeout covers the rare overlap. The first
connection to a database migrates an old nova-memory.md + memory.jsonl found beside it once (backup
first, inside one BEGIN IMMEDIATE, flagged in `meta`), after which nova-memory.md is only a
generated, read-only export (`Store.export` rewrites it after every change).
"""

from __future__ import annotations

import datetime
import difflib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path

MAX_FACT = 220
FORGOTTEN = -1
SOURCES = ("user", "auto")

# The files of the store, in the plugin's data folder.
DB_FILE = "nova.db"
MD_FILE = "nova-memory.md"
LOG_FILE = "memory.jsonl"
# How long a connection waits for another writer; the old code gave every connection this.
BUSY_TIMEOUT_S = 20

# The text of the old store's schema, byte for byte: SQLite keeps it in every existing database.
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS facts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, person TEXT NOT NULL DEFAULT 'unknown', category TEXT NOT NULL DEFAULT '',
  importance INTEGER NOT NULL DEFAULT 2, created REAL NOT NULL, updated REAL NOT NULL, source TEXT NOT NULL DEFAULT 'user',
  speaker TEXT NOT NULL DEFAULT '', superseded_by INTEGER, expires REAL);
CREATE INDEX IF NOT EXISTS facts_cur ON facts(superseded_by, person);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(text, category, content='facts', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
  INSERT INTO facts_fts(rowid, text, category) VALUES (new.id, new.text, new.category); END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text, category) VALUES ('delete', old.id, old.text, old.category); END;
CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE OF text, category ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text, category) VALUES ('delete', old.id, old.text, old.category);
  INSERT INTO facts_fts(rowid, text, category) VALUES (new.id, new.text, new.category); END;
CREATE TABLE IF NOT EXISTS digests(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL DEFAULT '', created REAL NOT NULL, person TEXT NOT NULL DEFAULT 'unknown',
  topics TEXT NOT NULL DEFAULT '', open_loops TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', user_turns INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS digests_created ON digests(created);
CREATE VIRTUAL TABLE IF NOT EXISTS digests_fts USING fts5(topics, open_loops, summary, content='digests', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS digests_ai AFTER INSERT ON digests BEGIN
  INSERT INTO digests_fts(rowid, topics, open_loops, summary) VALUES (new.id, new.topics, new.open_loops, new.summary); END;
"""  # noqa: E501 -- plain SQL, one statement part per line: tests/test_memory_in_session.py runs this text

_SECRET = re.compile(
    r"pass(word|code|phrase)|\bpin\b|\bpasswd\b|api[ _-]?key|secret|\btoken\b|credential|\bssn\b"
    r"|social security|\b(cvv|cvc|iban)\b|security code|verification code|one[- ]time|\botp\b"
    r"|\b2fa\b|private key|ssh key|bearer|\bsk-[A-Za-z0-9]|\bghp_|\bxox[bp]-",
    re.I,
)
_STOP = set(
    "a an the and or of to in on at for is are "  # noqa: SIM905 -- a word list reads best as text
    "was were be been i me my you your do does did what that this it about with from have has "
    "had know remember tell told user nova any anything something where when how he she who "
    "which they his her him".split()
)


def norm_person(p, default="household") -> str:
    """the legacy person column: a lowercase word, else 'household'. Nothing reads or filters by
    it any more (all facts are house facts)"""
    p = re.sub(r"[^a-z]", "", str(p or "").strip().lower())[:30]
    return p or default


# ------------------------------------------------------------------ text helpers
def clean(fact) -> str:
    s = re.sub(r"\s+", " ", str(fact or "")).strip(" -*\t\"'")
    return s[:MAX_FACT].rstrip().rstrip(".")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("'s", "")).strip()


def words(s: str) -> list[str]:
    return [w for w in _norm(s).split() if w not in _STOP and len(w) > 1]


def similar(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na == nb or (min(len(na), len(nb)) > 12 and (na in nb or nb in na)):
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.82


def refuse_reason(fact: str) -> str | None:
    if not fact or len(fact) < 4:
        return "empty"
    if _SECRET.search(fact):
        return "looks like a secret"
    if re.search(r"\d(?:[ -]?\d){5,}", fact):
        return "has a long number (code / card / phone)"
    return None


def score(query: str, fact: str) -> float:
    """fuzzy keyword score (typos, word stems): the fallback when FTS finds nothing"""
    qw, fw = words(query), words(fact)
    if not qw:
        return 0.0
    s = 0.0
    for q in qw:
        best = 0.0
        for w in fw:
            if q == w:
                best = 1.0
                break
            if len(q) >= 4 and (w.startswith(q[:4]) or q.startswith(w[:4])) and len(w) >= 4:
                best = max(best, 0.8)
            else:
                best = max(
                    best, difflib.SequenceMatcher(None, q, w).ratio() if len(q) >= 4 else 0.0
                )
        s += best if best >= 0.7 else 0.0
    return s / len(qw) + 0.1 * difflib.SequenceMatcher(None, _norm(query), _norm(fact)).ratio()


def fts_query(query: str) -> str:
    """a safe FTS5 query: the content words, each quoted (prefix match from 4 letters), OR-ed"""
    ws = [w for w in words(query) if w.isalnum()]
    return " OR ".join(f'"{w}"*' if len(w) >= 4 else f'"{w}"' for w in ws[:8])


def now() -> float:
    return time.time()


def _statements(script: str) -> list[str]:
    """split the schema script into statements (triggers contain ';' inside BEGIN ... END)"""
    out, buf = [], []
    for line in script.strip().splitlines():
        buf.append(line)
        if line.rstrip().endswith(";") and (
            not any(held.lstrip().upper().startswith("CREATE TRIGGER") for held in buf)
            or line.rstrip().upper().endswith("END;")
        ):
            out.append("\n".join(buf))
            buf = []
    if buf:
        out.append("\n".join(buf))
    return out


EXPORT_HEADER = (
    "# {name} long-term memory: GENERATED from nova.db after every change, read-only "
    "(edits here are overwritten).\n"
    "# Ask {name} to remember / forget, or use the memory tools. History (replaced and forgotten "
    "facts) stays in nova.db."
)


# ------------------------------------------------------------------ facts
CURRENT = "superseded_by IS NULL AND (expires IS NULL OR expires > :now)"


def current(c) -> list[sqlite3.Row]:
    """current facts, oldest first. Every fact is a house fact: nothing is filtered by who is
    talking or who it is about"""
    return c.execute(
        f"SELECT * FROM facts WHERE {CURRENT} ORDER BY created, id", {"now": now()}
    ).fetchall()


def find_similar(c, text: str) -> sqlite3.Row | None:
    for r in current(c):
        if similar(r["text"], text):
            return r
    return None


class Store:
    """The facts and digests of one load of the plugin, in `folder`; `name` is what the assistant
    is called (it heads the generated memory file); `max_chars` bounds the facts in the prompt."""

    def __init__(self, folder: Path, name: str, log: logging.Logger, max_chars: int):
        self.db_path = str(folder / DB_FILE)
        self.md_path = str(folder / MD_FILE)
        self.log_path = str(folder / LOG_FILE)
        self.name = name
        self.log = log
        self.max_chars = max_chars
        self._ready = False
        self._opening = threading.Lock()

    # -------------------------------------------------------------- audit log (append-only)
    def audit(self, source: str, add=(), remove=(), session="", **extra):
        if not (add or remove):
            return
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            line = (
                json.dumps(
                    {
                        "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "source": source,
                        "session": session,
                        "add": list(add),
                        "remove": list(remove),
                        **extra,
                    }
                )
                + "\n"
            )
            fd = os.open(
                self.log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644
            )  # one write: atomic enough between processes
            try:
                os.write(fd, line.encode())
            finally:
                os.close(fd)
        except OSError as e:
            self.log.warning("audit log write failed: %s", type(e).__name__)

    # -------------------------------------------------------------- connection + migration
    def connect(self) -> sqlite3.Connection:
        """a new autocommit connection (WAL, busy timeout); the schema and the one-time migration
        are done on first use"""
        p = self.db_path
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        # One thread sets the database up at a time: switching the journal mode does not wait for
        # a lock the way a write does, and the jobs after a conversation run in threads.
        with self._opening:
            fresh = not self._ready or not os.path.exists(p)
            c = sqlite3.connect(p, timeout=BUSY_TIMEOUT_S, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_S * 1000}")
            if fresh:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                self._ensure(c)
                self._ready = True
        return c

    def _ensure(self, c: sqlite3.Connection):
        c.execute("BEGIN IMMEDIATE")
        try:
            for stmt in _statements(SCHEMA):
                c.execute(stmt)
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        if c.execute("SELECT v FROM meta WHERE k='migrated_v1'").fetchone():
            return
        plan = self.migration_plan()
        if plan["facts"] or plan["removed"]:
            self.backup()
        c.execute("BEGIN IMMEDIATE")
        try:
            if c.execute(
                "SELECT v FROM meta WHERE k='migrated_v1'"
            ).fetchone():  # another process did it while we waited
                c.execute("ROLLBACK")
                return
            self._import(c, plan)
            c.execute(
                "INSERT OR REPLACE INTO meta(k, v) VALUES ('migrated_v1', ?)",
                (datetime.datetime.now().astimezone().isoformat(timespec="seconds"),),
            )
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        if plan["facts"]:
            self.audit(
                "migration",
                add=[f"{len(plan['facts'])} facts from the memory file"],
                remove=[f"{len(plan['removed'])} earlier removals kept as history"],
            )
        self.export(c)

    def _md_lines(self) -> list[str]:
        try:
            with open(self.md_path) as f:
                raw = f.read().splitlines()
        except (FileNotFoundError, OSError):
            return []
        return [
            re.sub(r"\s*\[pinned\]$", "", line.strip(" -*\t"))
            for line in raw
            if line.strip() and not line.lstrip().startswith("#")
        ]

    def _jsonl(self) -> list[dict]:
        out = []
        try:
            with open(self.log_path) as f:
                for line in f:
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(j, dict):
                        out.append(j)
        except (FileNotFoundError, OSError):
            pass
        return out

    def migration_plan(self) -> dict:
        """what the one-time migration would import:
        {facts: [(text, created, source)], removed: [(text, ts)]}. Reads only."""
        log = self._jsonl()
        info: dict[str, tuple[float, str]] = {}
        removed: dict[str, float] = {}
        for j in log:
            try:
                ts = datetime.datetime.fromisoformat(j.get("ts", "")).timestamp()
            except ValueError:
                ts = now()
            src = "auto" if j.get("source") == "auto" else "user"
            for t in j.get("add") or []:
                if isinstance(t, str):
                    info[_norm(clean(t))] = (ts, src)
                    removed.pop(_norm(clean(t)), None)
            for t in j.get("remove") or []:
                if isinstance(t, str) and t != "(error)":
                    removed[_norm(clean(t))] = ts
        facts, seen = [], set()
        for line in self._md_lines():
            t = clean(line)
            n = _norm(t)
            if not t or n in seen or refuse_reason(t):
                continue
            seen.add(n)
            ts, src = info.get(n, (now(), "user"))
            facts.append((t, ts, src))
        texts = {}
        for j in log:  # the text of each removal, as it was logged
            for t in j.get("remove") or []:
                if isinstance(t, str) and t != "(error)":
                    texts.setdefault(_norm(clean(t)), clean(t))
        gone = [
            (texts[n], ts)
            for n, ts in removed.items()
            if n not in seen and n in texts and not refuse_reason(texts[n])
        ]
        return {"facts": facts, "removed": gone}

    def backup(self) -> str | None:
        """copy the memory file and the audit log to <db dir>/backup-<date>[-n]/ (never overwrites
        an earlier backup)"""
        srcs = [p for p in (self.md_path, self.log_path) if os.path.exists(p)]
        if not srcs:
            return None
        base = os.path.join(
            os.path.dirname(self.db_path), "backup-" + datetime.date.today().isoformat()
        )
        d, n = base, 1
        while os.path.exists(d):
            n += 1
            d = f"{base}-{n}"
        os.makedirs(d)
        for p in srcs:
            shutil.copy2(p, os.path.join(d, os.path.basename(p)))
        return d

    def _import(self, c: sqlite3.Connection, plan: dict):
        for text, ts, src in plan["facts"]:
            c.execute(
                "INSERT INTO facts(text, person, category, importance, created, updated, source,"
                " speaker) VALUES (?,?,?,?,?,?,?,?)",
                (text, "household", "", 2, ts, ts, src, ""),
            )
        for text, ts in plan["removed"]:
            c.execute(
                "INSERT INTO facts(text, person, category, importance, created, updated, source,"
                " speaker, superseded_by) VALUES (?,?,?,?,?,?,?,?,?)",
                (text, "household", "", 1, ts, ts, "user", "", FORGOTTEN),
            )

    # ---------------------------------------------------------- export (nova-memory.md, generated)
    def export(self, c: sqlite3.Connection | None = None):
        own = c is None
        c = c or self.connect()
        try:
            rows = c.execute(
                f"SELECT * FROM facts WHERE {CURRENT} ORDER BY created, id", {"now": now()}
            ).fetchall()
        finally:
            if own:
                c.close()
        lines = [EXPORT_HEADER.replace("{name}", self.name), ""]
        for r in rows:
            lines.append("- " + r["text"] + (" [pinned]" if r["importance"] >= 3 else ""))
        p = self.md_path
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            tmp = f"{p}.{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                f.write("\n".join(lines) + "\n")
            os.replace(tmp, p)
        except OSError as e:
            self.log.warning("could not write the memory export: %s", type(e).__name__)

    # -------------------------------------------------------------- facts
    def current_facts(self) -> list[sqlite3.Row]:
        c = self.connect()
        try:
            return current(c)
        finally:
            c.close()

    def add(
        self,
        text,
        *,
        person: str = "",
        category: str = "",
        importance: int = 2,
        source: str = "user",
        session: str = "",
        audit_source: str = "",
    ) -> dict:
        t = clean(text)
        why = refuse_reason(t)
        if why:
            return {"saved": False, "reason": why}
        p = norm_person(person)
        imp = max(1, min(3, int(importance or 2)))
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")  # the duplicate check and the insert are one step
            ex = find_similar(c, t)
            if ex is not None:
                if imp > ex["importance"]:
                    c.execute(
                        "UPDATE facts SET importance=?, updated=? WHERE id=?",
                        (imp, now(), ex["id"]),
                    )
                c.execute("COMMIT")
                return {
                    "saved": False,
                    "reason": "already known",
                    "existing": ex["text"],
                    "id": ex["id"],
                }
            cur = c.execute(
                "INSERT INTO facts(text, person, category, importance, created, updated, source,"
                " speaker) VALUES (?,?,?,?,?,?,?,?)",
                (
                    t,
                    p,
                    (category or "").strip().lower()[:30],
                    imp,
                    now(),
                    now(),
                    source if source in SOURCES else "user",
                    "",
                ),
            )
            c.execute("COMMIT")
            fid = cur.lastrowid
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
        self.audit(audit_source or source, add=[t], session=session, id=fid, person=p)
        self.export()
        return {"saved": True, "fact": t, "id": fid, "person": p}

    def supersede(
        self,
        fact_id: int,
        new_text: str | None,
        *,
        source: str = "user",
        session: str = "",
        protect_pinned: bool = False,
        importance: int | None = None,
        category: str | None = None,
        person: str = "",
    ) -> dict:
        """retire fact_id (kept as history, superseded_by = the new fact, or -1 when new_text is
        empty = forgotten) and add its replacement, which inherits category / importance unless
        given"""
        t = clean(new_text) if new_text else ""
        if t and (why := refuse_reason(t)):
            return {"saved": False, "reason": why}
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute(
                "SELECT * FROM facts WHERE id=? AND superseded_by IS NULL", (int(fact_id),)
            ).fetchone()
            if old is None:
                c.execute("ROLLBACK")
                return {"saved": False, "reason": "no such current fact"}
            if protect_pinned and old["importance"] >= 3:
                c.execute("ROLLBACK")
                return {"saved": False, "reason": "pinned"}
            if t and similar(old["text"], t) and _norm(old["text"]) == _norm(t):
                c.execute("ROLLBACK")
                return {
                    "saved": False,
                    "reason": "already known",
                    "existing": old["text"],
                    "id": old["id"],
                }
            new_id = FORGOTTEN
            if t:
                p = norm_person(person) if person else old["person"]
                cur = c.execute(
                    "INSERT INTO facts(text, person, category, importance, created, updated,"
                    " source, speaker) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        t,
                        p,
                        old["category"] if category is None else category.strip().lower()[:30],
                        max(1, min(3, importance or old["importance"])),
                        now(),
                        now(),
                        source if source in SOURCES else "user",
                        "",
                    ),
                )
                new_id = cur.lastrowid
            c.execute(
                "UPDATE facts SET superseded_by=?, updated=? WHERE id=?",
                (new_id, now(), old["id"]),
            )
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
        self.audit(
            source,
            add=[t] if t else [],
            remove=[old["text"]],
            session=session,
            id=new_id if t else None,
            replaces=old["id"],
        )
        self.export()
        return {
            "saved": bool(t),
            "fact": t,
            "id": new_id,
            "replaced": old["text"],
            "replaced_id": old["id"],
        }

    def forget(self, fact_id: int, *, source: str = "user", session: str = "") -> dict:
        r = self.supersede(fact_id, None, source=source, session=session)
        return (
            {"forgot": r["replaced"]}
            if "replaced" in r
            else {"forgot": False, "reason": r.get("reason", "nothing matching")}
        )

    def search(self, query: str = "", limit: int = 8) -> list[sqlite3.Row]:
        """current facts for a query: FTS (bm25), then the fuzzy fallback; an empty query = the
        newest. All facts are visible"""
        c = self.connect()
        try:
            rows = current(c)
            if not words(query):
                return rows[-limit:][::-1]
            ids = {r["id"]: r for r in rows}
            hits: list[sqlite3.Row] = []
            q = fts_query(query)
            if q:
                try:
                    for h in c.execute(
                        "SELECT rowid FROM facts_fts WHERE facts_fts MATCH ?"
                        " ORDER BY bm25(facts_fts) LIMIT 50",
                        (q,),
                    ):
                        if h[0] in ids:
                            hits.append(ids[h[0]])
                except sqlite3.OperationalError:
                    pass
            if not hits:
                sc = sorted(
                    ((score(query, r["text"]), r["id"], r) for r in rows),
                    key=lambda t: (-t[0], -t[1]),
                )
                hits = [r for s, _, r in sc if s >= 0.4]
            return hits[:limit]
        finally:
            c.close()

    def best_match(self, query: str) -> sqlite3.Row | None:
        c = self.connect()
        try:
            rows = current(c)
        finally:
            c.close()
        q = clean(query)
        sc = sorted(
            (
                (score(q, r["text"]) + (0.5 if similar(q, r["text"]) else 0), r["id"], r)
                for r in rows
            ),
            key=lambda t: (-t[0], -t[1]),
        )
        return sc[0][2] if sc and sc[0][0] >= 0.6 else None

    def prompt_facts(self, budget: int | None = None) -> list[str]:
        """the facts that go into the system prompt, within `budget` characters: pinned first,
        then by importance and recency; shown oldest first"""
        budget = self.max_chars if budget is None else budget
        c = self.connect()
        try:
            rows = current(c)
        finally:
            c.close()
        keep, n = [], 0
        for r in sorted(rows, key=lambda r: (-r["importance"], -r["updated"], -r["id"])):
            t = r["text"].rstrip(".")
            if n + len(t) > budget:
                continue
            keep.append(r)
            n += len(t) + 2
        return [r["text"].rstrip(".") for r in sorted(keep, key=lambda r: (r["created"], r["id"]))]

    # -------------------------------------------------------------- digests
    def add_digest(
        self,
        session: str,
        person: str,
        topics: str,
        open_loops: str,
        summary: str,
        user_turns: int,
        created: float | None = None,
    ) -> int:
        c = self.connect()
        try:
            cur = c.execute(
                "INSERT INTO digests(session, created, person, topics, open_loops, summary,"
                " user_turns) VALUES (?,?,?,?,?,?,?)",
                (
                    session,
                    created or now(),
                    norm_person(person),
                    topics[:200],
                    open_loops[:200],
                    summary[:400],
                    user_turns,
                ),
            )
            return int(cur.lastrowid or 0)
        finally:
            c.close()

    def digests(
        self, days: float | None = None, before: float | None = None, limit: int = 20
    ) -> list[sqlite3.Row]:
        """newest first; days = only the last so-many days; before = only those created before
        this time"""
        c = self.connect()
        try:
            q, a = "SELECT * FROM digests WHERE 1=1", []
            if days is not None:
                q += " AND created >= ?"
                a.append(now() - days * 86400)
            if before is not None:
                q += " AND created < ?"
                a.append(before)
            return c.execute(q + " ORDER BY created DESC, id DESC LIMIT ?", a + [limit]).fetchall()
        finally:
            c.close()

    def search_digests(
        self, query: str = "", days: float | None = None, limit: int = 5
    ) -> list[sqlite3.Row]:
        if not words(query):
            return self.digests(days, limit=limit)
        c = self.connect()
        try:
            hits = []
            q = fts_query(query)
            cutoff = now() - days * 86400 if days else 0
            if q:
                try:
                    for h in c.execute(
                        "SELECT rowid FROM digests_fts WHERE digests_fts MATCH ?"
                        " ORDER BY bm25(digests_fts) LIMIT 50",
                        (q,),
                    ):
                        r = c.execute(
                            "SELECT * FROM digests WHERE id=? AND created>=?", (h[0], cutoff)
                        ).fetchone()
                        if r:
                            hits.append(r)
                except sqlite3.OperationalError:
                    pass
            return hits[:limit]
        finally:
            c.close()

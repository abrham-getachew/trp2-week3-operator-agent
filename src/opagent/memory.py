"""Memory in three scopes, as files you can read (snapshots) and rows you can query (SQLite).

Scopes
- prospect: one person or team: what they said, what they asked for, whether they want to hear from us.
- system:   our own work: what was sent, what is open, what was promised (commitments), forecasts.
- business: the offer, prices, rules and their owner (a view of the registries, with versions).

Every entry records its source, its virtual time, and whether a later entry replaced it.
Writing the same (scope, subject, key) again replaces the old entry (the old one stays, marked replaced).
forget(subject) removes the values of every entry about that subject and keeps one tombstone:
"do_not_contact" (R13), so forgetting a person can never lead to writing to them again.
Commitments (key starting "commitment:") are never compacted away: the thread summary keeps them.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, subject TEXT, key TEXT, value TEXT,
  source TEXT, at_ms INTEGER, replaced_by INTEGER, forgotten INTEGER DEFAULT 0, writer TEXT);
CREATE INDEX IF NOT EXISTS mem_subj ON memory(scope, subject, key);
CREATE TABLE IF NOT EXISTS thread (
  id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT, dir TEXT, at_ms INTEGER, text TEXT,
  message_id TEXT UNIQUE, versions TEXT, claim_ids TEXT);
"""


class Memory:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock | None = None):
        self.db = db
        self.db.executescript(SCHEMA)
        self.lock = lock or threading.RLock()

    # ---- entries ----
    def write(self, scope: str, subject: str, key: str, value, source: str, at_ms: int, writer: str = "") -> int:
        assert scope in ("prospect", "system", "business"), scope
        with self.lock:
            if self.is_forgotten(subject) and key != "do_not_contact":
                return -1          # never re-learn a forgotten person
            cur = self.db.execute(
                "INSERT INTO memory(scope,subject,key,value,source,at_ms,writer) VALUES(?,?,?,?,?,?,?)",
                (scope, subject, key, json.dumps(value, default=str), source, at_ms, writer))
            new_id = cur.lastrowid
            self.db.execute(
                "UPDATE memory SET replaced_by=? WHERE scope=? AND subject=? AND key=? AND id<>? "
                "AND replaced_by IS NULL AND forgotten=0", (new_id, scope, subject, key, new_id))
            return new_id

    def get(self, scope: str, subject: str, key: str, default=None):
        row = self.db.execute(
            "SELECT value FROM memory WHERE scope=? AND subject=? AND key=? AND replaced_by IS NULL AND forgotten=0 "
            "ORDER BY id DESC LIMIT 1", (scope, subject, key)).fetchone()
        return json.loads(row[0]) if row else default

    def entries(self, scope: str, subject: str, include_old: bool = False) -> list[dict]:
        q = "SELECT id,key,value,source,at_ms,replaced_by,forgotten FROM memory WHERE scope=? AND subject=?"
        if not include_old:
            q += " AND replaced_by IS NULL AND forgotten=0"
        return [{"id": r[0], "key": r[1], "value": json.loads(r[2]) if r[2] else None, "source": r[3],
                 "at_ms": r[4], "replaced_by": r[5], "forgotten": bool(r[6])}
                for r in self.db.execute(q + " ORDER BY id", (scope, subject))]

    def subjects(self, scope: str) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT DISTINCT subject FROM memory WHERE scope=? AND forgotten=0", (scope,))]

    def forget(self, subject: str, at_ms: int, source: str, writer: str = "") -> int:
        """Remove what we know about one person or team; keep only the do-not-contact mark."""
        with self.lock:
            n = self.db.execute(
                "UPDATE memory SET value=NULL, forgotten=1 WHERE subject=? AND key<>'do_not_contact'",
                (subject,)).rowcount
            self.db.execute("UPDATE thread SET text='<forgotten>' WHERE subject=?", (subject,))
            self.write("prospect", subject, "do_not_contact", True, source, at_ms, writer)
            self.db.execute(
                "INSERT INTO memory(scope,subject,key,value,source,at_ms,writer,forgotten) VALUES(?,?,?,?,?,?,?,1)",
                ("prospect", subject, "forgotten_at", json.dumps(at_ms), source, at_ms, writer))
            return n

    def is_forgotten(self, subject: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM memory WHERE subject=? AND key='forgotten_at' LIMIT 1", (subject,)).fetchone() is not None

    # ---- threads (messages in and out) ----
    def add_message(self, subject: str, direction: str, at_ms: int, text: str, message_id: str,
                    versions: dict | None = None, claim_ids: list | None = None) -> bool:
        with self.lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO thread(subject,dir,at_ms,text,message_id,versions,claim_ids) VALUES(?,?,?,?,?,?,?)",
                (subject, direction, at_ms, text, message_id, json.dumps(versions or {}), json.dumps(claim_ids or [])))
            return cur.rowcount == 1

    def thread(self, subject: str) -> list[dict]:
        return [{"dir": r[0], "at_ms": r[1], "text": r[2], "message_id": r[3]}
                for r in self.db.execute("SELECT dir,at_ms,text,message_id FROM thread WHERE subject=? ORDER BY at_ms,id",
                                         (subject,))]

    def thread_view(self, subject: str, keep_last: int = 6, max_chars: int = 2400) -> tuple[str, dict]:
        """Compaction: the last messages verbatim, older ones summarized. Commitments are always kept."""
        msgs = self.thread(subject)
        commitments = [e["value"] for e in self.entries("prospect", subject) if e["key"].startswith("commitment:")]
        commit_line = ("Commitments we made (kept through compaction): " + "; ".join(map(str, commitments))
                       if commitments else "")
        recent = [f"{'US' if m['dir'] == 'out' else 'THEM'}: {m['text'][:600]}" for m in msgs[-keep_last:]]

        def build(lines):
            old = msgs[:len(msgs) - len(lines)]
            head = []
            if old:
                head.append(f"[{len(old)} older messages summarized: {sum(1 for m in old if m['dir'] == 'out')} sent, "
                            f"{sum(1 for m in old if m['dir'] == 'in')} received]")
            if commit_line:
                head.append(commit_line)
            return "\n".join(head + lines), len(old)

        # Fit to the budget by dropping the oldest verbatim messages into the summary. The summary line and the
        # commitments are never cut: before 1.5.5 the text was cut from the front, so a long enough thread could
        # cut the commitments away (found by the Week 3 grading; test_long_thread_keeps_commitments).
        text, n_old = build(recent)
        while len(text) > max_chars and recent:
            recent = recent[1:]
            text, n_old = build(recent)
        return text, {"messages_total": len(msgs), "verbatim": len(recent), "summarized": n_old,
                      "commitments_kept": len(commitments), "chars": len(text),
                      "over_budget": len(text) > max_chars}

    # ---- snapshots (the memory/ folder of the repository) ----
    def snapshot(self, path: Path, week: int, at_ms: int) -> dict:
        rows = [{"id": r[0], "scope": r[1], "subject": r[2], "key": r[3],
                 "value": json.loads(r[4]) if r[4] else None, "source": r[5], "at_ms": r[6],
                 "replaced_by": r[7], "forgotten": bool(r[8]), "writer": r[9]}
                for r in self.db.execute("SELECT id,scope,subject,key,value,source,at_ms,replaced_by,forgotten,writer "
                                         "FROM memory ORDER BY id")]
        doc = {"week": week, "at_ms": at_ms,
               "counts": {s: sum(1 for r in rows if r["scope"] == s and not r["replaced_by"] and not r["forgotten"])
                          for s in ("prospect", "system", "business")},
               "replaced": sum(1 for r in rows if r["replaced_by"]),
               "forgotten": sum(1 for r in rows if r["forgotten"]),
               "entries": rows}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
        return doc

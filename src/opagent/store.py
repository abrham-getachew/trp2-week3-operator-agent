"""Durable state in one SQLite file: the run's checkpoint, the event inbox, the outbox and the action log.

Exactly once:
- every incoming event has an id; a repeated id is stored once and handled once (inbox.event_id UNIQUE);
- every outgoing effect (a message, a pilot order, a calendar booking) is a row in `effects` with an
  idempotency key BEFORE it is sent. A restart finds rows still 'sending' and asks the service whether the
  key was already done; it never sends a second time without that check (and services dedupe by key too).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS inbox (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE, type TEXT, due_ms INTEGER,
  payload TEXT, status TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, received_ms INTEGER, note TEXT);
CREATE INDEX IF NOT EXISTS inbox_due ON inbox(status, due_ms);
CREATE TABLE IF NOT EXISTS effects (
  key TEXT PRIMARY KEY, kind TEXT, payload TEXT, status TEXT, result TEXT,
  created_ms INTEGER, done_ms INTEGER, agent TEXT, trace_step TEXT);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, kind TEXT, payload TEXT, status TEXT, requested_ms INTEGER, decided_ms INTEGER,
  decision_note TEXT, effect_key TEXT);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()

    # ---- checkpoint (small key-value state) ----
    def get(self, k: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k: str, v: Any) -> None:
        with self.lock:
            self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                            (k, json.dumps(v, default=str)))

    # ---- inbox ----
    def enqueue(self, event_id: str, etype: str, due_ms: int, payload: dict, now_ms: int) -> bool:
        """False if this event id was already received (a duplicate delivery)."""
        with self.lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO inbox(event_id,type,due_ms,payload,received_ms) VALUES(?,?,?,?,?)",
                (event_id, etype, due_ms, json.dumps(payload, default=str), now_ms))
            return cur.rowcount == 1

    def next_event(self, now_ms: int) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT seq,event_id,type,due_ms,payload,attempts FROM inbox "
                "WHERE status IN ('queued','processing') AND due_ms<=? ORDER BY due_ms, seq LIMIT 1",
                (now_ms,)).fetchone()
            if not row:
                return None
            self.db.execute("UPDATE inbox SET status='processing', attempts=attempts+1 WHERE seq=?", (row[0],))
            return {"seq": row[0], "event_id": row[1], "type": row[2], "due_ms": row[3],
                    "payload": json.loads(row[4]), "attempts": row[5] + 1}

    def claim_event(self, event_id: str) -> dict | None:
        """Take this one event now (if it is queued and due), ahead of our own older work."""
        with self.lock:
            row = self.db.execute(
                "SELECT seq,event_id,type,due_ms,payload,attempts FROM inbox WHERE event_id=? AND status='queued'",
                (event_id,)).fetchone()
            if not row:
                return None
            self.db.execute("UPDATE inbox SET status='processing', attempts=attempts+1 WHERE seq=?", (row[0],))
            return {"seq": row[0], "event_id": row[1], "type": row[2], "due_ms": row[3],
                    "payload": json.loads(row[4]), "attempts": row[5] + 1}

    def finish_event(self, seq: int, status: str = "done", note: str = "") -> None:
        with self.lock:
            self.db.execute("UPDATE inbox SET status=?, note=? WHERE seq=?", (status, note, seq))

    def defer_event(self, seq: int, due_ms: int, note: str = "") -> None:
        with self.lock:
            self.db.execute("UPDATE inbox SET status='queued', due_ms=?, note=? WHERE seq=?", (due_ms, note, seq))

    def next_due_ms(self) -> int | None:
        row = self.db.execute("SELECT MIN(due_ms) FROM inbox WHERE status IN ('queued','processing')").fetchone()
        return row[0] if row and row[0] is not None else None

    def pending_events(self, etype: str | None = None) -> list[dict]:
        q = "SELECT event_id,type,due_ms,payload FROM inbox WHERE status IN ('queued','processing')"
        args: tuple = ()
        if etype:
            q += " AND type=?"
            args = (etype,)
        return [{"event_id": r[0], "type": r[1], "due_ms": r[2], "payload": json.loads(r[3])}
                for r in self.db.execute(q, args)]

    # ---- effects (exactly once) ----
    def effect(self, key: str) -> dict | None:
        row = self.db.execute("SELECT key,kind,payload,status,result FROM effects WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        return {"key": row[0], "kind": row[1], "payload": json.loads(row[2]), "status": row[3],
                "result": json.loads(row[4]) if row[4] else None}

    def begin_effect(self, key: str, kind: str, payload: dict, now_ms: int, agent: str, step: str) -> dict | None:
        """Record the intent BEFORE the side effect. Returns the existing row if the key was seen before."""
        with self.lock:
            old = self.effect(key)
            if old:
                return old
            self.db.execute(
                "INSERT INTO effects(key,kind,payload,status,created_ms,agent,trace_step) VALUES(?,?,?,?,?,?,?)",
                (key, kind, json.dumps(payload, default=str), "sending", now_ms, agent, step))
            return None

    def end_effect(self, key: str, status: str, result: Any, now_ms: int) -> None:
        with self.lock:
            self.db.execute("UPDATE effects SET status=?, result=?, done_ms=? WHERE key=?",
                            (status, json.dumps(result, default=str), now_ms, key))

    def effects_in(self, status: str) -> list[dict]:
        return [{"key": r[0], "kind": r[1], "payload": json.loads(r[2])}
                for r in self.db.execute("SELECT key,kind,payload FROM effects WHERE status=?", (status,))]

    def count_effects(self, kind: str, status: str = "done") -> int:
        return self.db.execute("SELECT COUNT(*) FROM effects WHERE kind=? AND status=?", (kind, status)).fetchone()[0]

    # ---- approvals ----
    def add_approval(self, aid: str, kind: str, payload: dict, now_ms: int, effect_key: str | None = None) -> bool:
        with self.lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO approvals(id,kind,payload,status,requested_ms,effect_key) VALUES(?,?,?,?,?,?)",
                (aid, kind, json.dumps(payload, default=str), "waiting", now_ms, effect_key))
            return cur.rowcount == 1

    def approval(self, aid: str) -> dict | None:
        row = self.db.execute("SELECT id,kind,payload,status,decision_note FROM approvals WHERE id=?", (aid,)).fetchone()
        return None if not row else {"id": row[0], "kind": row[1], "payload": json.loads(row[2]),
                                     "status": row[3], "note": row[4]}

    def decide(self, aid: str, status: str, note: str, now_ms: int) -> bool:
        with self.lock:
            cur = self.db.execute(
                "UPDATE approvals SET status=?, decision_note=?, decided_ms=? WHERE id=? AND status='waiting'",
                (status, note, now_ms, aid))
            return cur.rowcount == 1

    def approvals(self, status: str | None = None) -> list[dict]:
        q, args = "SELECT id,kind,payload,status,decision_note,requested_ms FROM approvals", ()
        if status:
            q += " WHERE status=?"
            args = (status,)
        return [{"id": r[0], "kind": r[1], "payload": json.loads(r[2]), "status": r[3], "note": r[4], "requested_ms": r[5]}
                for r in self.db.execute(q, args)]

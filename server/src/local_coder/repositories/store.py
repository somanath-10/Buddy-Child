"""SQLite persistence; one connection per transaction, never a shared mutable connection."""

import datetime as dt
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, spec TEXT NOT NULL,
                artifact_path TEXT, result TEXT, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS events_run ON events(run_id, sequence);
            CREATE TABLE IF NOT EXISTS approvals (
                id TEXT PRIMARY KEY, run_id TEXT NOT NULL, action TEXT NOT NULL,
                details TEXT NOT NULL, challenge TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS approvals_run ON approvals(run_id, status);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def recover(self):
        """A restart never silently resumes an approval or an interrupted model action."""
        with self.connect() as db:
            db.execute("UPDATE approvals SET status='denied' WHERE status='pending'")
            db.execute(
                "UPDATE runs SET status='interrupted' WHERE status IN ('queued','running','waiting_approval','cancelling','applying')"
            )

    def create(self, run_id: str, spec: dict):
        with self.connect() as db:
            db.execute(
                "INSERT INTO runs VALUES (?, 'queued', ?, NULL, NULL, ?)", (run_id, json.dumps(spec), now())
            )

    @staticmethod
    def unpack(row):
        if row is None:
            return None
        result = dict(row)
        for key in ["spec", "result", "payload", "details"]:
            if key in result and result[key] is not None:
                result[key] = json.loads(result[key])
        return result

    def get(self, run_id: str):
        with self.connect() as db:
            return self.unpack(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def list(self):
        with self.connect() as db:
            return [
                self.unpack(row)
                for row in db.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 100")
            ]

    def update(self, run_id: str, **fields):
        allowed = {"status", "artifact_path", "result"}
        if not fields or not fields.keys() <= allowed:
            raise ValueError("Invalid run fields")
        values = [json.dumps(v) if k == "result" else v for k, v in fields.items()]
        with self.connect() as db:
            db.execute(
                "UPDATE runs SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=?", [*values, run_id]
            )

    def event(self, run_id: str, kind: str, payload: dict[str, Any]):
        with self.connect() as db:
            db.execute(
                "INSERT INTO events(run_id, kind, payload, created_at) VALUES(?,?,?,?)",
                (run_id, kind, json.dumps(payload), now()),
            )

    def events(self, run_id: str, after: int = 0):
        with self.connect() as db:
            return [
                self.unpack(row)
                for row in db.execute(
                    "SELECT sequence,kind,payload,created_at FROM events WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT 500",
                    (run_id, after),
                )
            ]

    def add_approval(self, item: dict):
        with self.connect() as db:
            db.execute(
                "INSERT INTO approvals VALUES(?,?,?,?,?,'pending',?)",
                (
                    item["id"],
                    item["run_id"],
                    item["action"],
                    json.dumps(item["details"]),
                    item["challenge"],
                    now(),
                ),
            )

    def approval(self, approval_id: str):
        with self.connect() as db:
            return self.unpack(db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone())

    def pending(self, run_id: str):
        with self.connect() as db:
            return self.unpack(
                db.execute(
                    "SELECT * FROM approvals WHERE run_id=? AND status='pending' ORDER BY created_at LIMIT 1",
                    (run_id,),
                ).fetchone()
            )

    def decide(self, approval_id: str, challenge: str, decision: str):
        status = {"approve": "approved", "deny": "denied"}.get(decision)
        if status is None:
            raise Conflict("Invalid decision")
        with self.connect() as db:
            result = db.execute(
                "UPDATE approvals SET status=? WHERE id=? AND challenge=? AND status='pending'",
                (status, approval_id, challenge),
            )
            if result.rowcount != 1:
                raise Conflict("Approval is stale, already decided, or has an invalid challenge")

    def deny_pending(self, run_id: str):
        with self.connect() as db:
            db.execute("UPDATE approvals SET status='denied' WHERE run_id=? AND status='pending'", (run_id,))

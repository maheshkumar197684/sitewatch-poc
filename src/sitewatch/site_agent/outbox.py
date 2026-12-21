"""Durable SQLite outbox: nothing is lost while central is unreachable."""

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

OutboxKind = Literal["incident", "snapshot", "clip", "heartbeat", "motion"]

_PRIORITY = {"incident": 0, "snapshot": 1, "clip": 1, "heartbeat": 2, "motion": 2}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    body BLOB NOT NULL,
    content_type TEXT NOT NULL,
    seq INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL
)
"""


@dataclass(frozen=True)
class OutboxItem:
    id: int
    kind: OutboxKind
    key: str
    body: bytes
    content_type: str
    seq: int
    attempts: int
    site_id: str


class Outbox:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute(_SCHEMA)
            self._db.commit()

    def enqueue(
        self,
        kind: OutboxKind,
        key: str,
        body: bytes,
        content_type: str,
        seq: int = 0,
        *,
        site_id: str,
    ) -> None:
        with self._lock:
            if kind in ("incident", "heartbeat"):
                row = self._db.execute(
                    "SELECT id, seq FROM outbox WHERE site_id=? AND kind=? AND key=? "
                    "ORDER BY id DESC LIMIT 1",
                    (site_id, kind, key),
                ).fetchone()
                if row is not None:
                    pending_id, pending_seq = row
                    # heartbeats always replace; incidents only when strictly newer
                    if kind == "heartbeat" or seq > pending_seq:
                        self._db.execute(
                            "UPDATE outbox SET body=?, content_type=?, seq=?, attempts=0, "
                            "next_attempt_at=0 WHERE id=?",
                            (body, content_type, seq, pending_id),
                        )
                        self._db.commit()
                    return
            self._db.execute(
                "INSERT INTO outbox (site_id, kind, key, body, content_type, seq, priority) "
                "VALUES (?,?,?,?,?,?,?)",
                (site_id, kind, key, body, content_type, seq, _PRIORITY[kind]),
            )
            self._db.commit()

    def due(self, now: datetime, limit: int = 50) -> list[OutboxItem]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, kind, key, body, content_type, seq, attempts, site_id FROM outbox "
                "WHERE next_attempt_at <= ? ORDER BY priority, id LIMIT ?",
                (now.timestamp(), limit),
            ).fetchall()
        return [
            OutboxItem(
                id=r[0],
                kind=r[1],
                key=r[2],
                body=bytes(r[3]),
                content_type=r[4],
                seq=r[5],
                attempts=r[6],
                site_id=r[7],
            )
            for r in rows
        ]

    def mark_sent(self, item_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM outbox WHERE id=?", (item_id,))
            self._db.commit()

    def mark_failed(self, item_id: int, now: datetime) -> None:
        with self._lock:
            row = self._db.execute("SELECT attempts FROM outbox WHERE id=?", (item_id,)).fetchone()
            if row is None:
                return
            attempts = row[0] + 1
            delay = min(60, 2**attempts)
            self._db.execute(
                "UPDATE outbox SET attempts=?, next_attempt_at=? WHERE id=?",
                (attempts, now.timestamp() + delay, item_id),
            )
            self._db.commit()

    def pending_count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])

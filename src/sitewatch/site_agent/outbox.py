"""Durable SQLite outbox: nothing is lost while central is unreachable."""

import sqlite3
import threading
from collections.abc import Collection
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
    priority INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
)
"""

_DEAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS dead_letter (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    body BLOB NOT NULL,
    content_type TEXT NOT NULL,
    seq INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    rejected_at REAL NOT NULL,
    status_code INTEGER NOT NULL,
    reason TEXT NOT NULL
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
    version: int = 0


class Outbox:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute(_SCHEMA)
            self._db.execute(_DEAD_SCHEMA)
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
                            "next_attempt_at=0, version=version+1 WHERE id=?",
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

    def due(
        self, now: datetime, limit: int = 50, site_ids: Collection[str] | None = None
    ) -> list[OutboxItem]:
        """Items ready to send, fair across sites.

        Ordered by kind priority (incidents first), then round-robin across sites
        (ROW_NUMBER per site), then age, so one site's backlog can never fill the batch
        ahead of another site's incident. ``site_ids`` restricts the batch to sites the
        caller can actually deliver for; other sites' items stay pending untouched.
        """
        params: list[object] = [now.timestamp()]
        site_filter = ""
        if site_ids is not None:
            ids = sorted(site_ids)
            if not ids:
                return []
            site_filter = f" AND site_id IN ({','.join('?' * len(ids))})"
            params.extend(ids)
        params.append(limit)
        # The window runs over the narrow columns only and is cut to `limit` before joining back
        # for the bodies: materialising every due row's BLOB (clips during an outage) for the
        # window held the lock for seconds (R50).
        with self._lock:
            rows = self._db.execute(
                "SELECT o.id, o.kind, o.key, o.body, o.content_type, o.seq, o.attempts, "
                "o.site_id, o.version "
                "FROM (SELECT id, priority, ROW_NUMBER() OVER "
                "(PARTITION BY site_id ORDER BY priority, id) AS site_rank "
                f"FROM outbox WHERE next_attempt_at <= ?{site_filter} "
                "ORDER BY priority, site_rank, id LIMIT ?) AS r "
                "JOIN outbox AS o ON o.id = r.id "
                "ORDER BY r.priority, r.site_rank, r.id",
                params,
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
                version=r[8],
            )
            for r in rows
        ]

    def pending_sites(self) -> set[str]:
        """Site ids that have at least one pending item (due or backing off)."""
        with self._lock:
            rows = self._db.execute("SELECT DISTINCT site_id FROM outbox").fetchall()
        return {str(r[0]) for r in rows}

    def mark_sent(self, item_id: int, version: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM outbox WHERE id=? AND version=?", (item_id, version))
            self._db.commit()

    def mark_failed(self, item_id: int, version: int, now: datetime) -> None:
        with self._lock:
            row = self._db.execute(
                "SELECT attempts FROM outbox WHERE id=? AND version=?", (item_id, version)
            ).fetchone()
            if row is None:
                return
            attempts = row[0] + 1
            delay = min(60, 2**attempts)
            self._db.execute(
                "UPDATE outbox SET attempts=?, next_attempt_at=? WHERE id=? AND version=?",
                (attempts, now.timestamp() + delay, item_id, version),
            )
            self._db.commit()

    def dead_letter(
        self, item_id: int, version: int, now: datetime, status_code: int, reason: str
    ) -> None:
        """Move a permanently rejected item to the dead_letter table (one transaction)."""
        with self._lock:
            with self._db:
                self._db.execute(
                    "INSERT INTO dead_letter (site_id, kind, key, body, content_type, seq, "
                    "attempts, next_attempt_at, priority, version, rejected_at, status_code, "
                    "reason) SELECT site_id, kind, key, body, content_type, seq, attempts, "
                    "next_attempt_at, priority, version, ?, ?, ? FROM outbox "
                    "WHERE id=? AND version=?",
                    (now.timestamp(), status_code, reason, item_id, version),
                )
                self._db.execute("DELETE FROM outbox WHERE id=? AND version=?", (item_id, version))

    def dead_letter_count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM dead_letter").fetchone()[0])

    def pending_count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])

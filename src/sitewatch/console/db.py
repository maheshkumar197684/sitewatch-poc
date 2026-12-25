"""SQLite storage for the central console."""

import json
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sitewatch.clock import Clock
from sitewatch.console.settings import SiteRecord
from sitewatch.contracts import Heartbeat, IncidentUpsert, MotionTriggerBatch, Verdict, max_verdict

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    site_id TEXT PRIMARY KEY, name TEXT NOT NULL, site_type TEXT NOT NULL,
    timezone TEXT NOT NULL, last_heartbeat_at TEXT, cameras_json TEXT,
    config_version TEXT, config_error TEXT, clock_skew_s REAL
);
CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY, site_id TEXT NOT NULL, camera TEXT NOT NULL,
    seq INTEGER NOT NULL, verdict TEXT NOT NULL, priority TEXT NOT NULL,
    labels_json TEXT NOT NULL, top_score REAL NOT NULL, rule_ids_json TEXT NOT NULL,
    reasons_json TEXT NOT NULL, frigate_event_ids_json TEXT NOT NULL,
    started_at TEXT NOT NULL, updated_at TEXT NOT NULL, ended_at TEXT,
    condition_met_at TEXT, received_at TEXT NOT NULL, first_alert_received_at TEXT,
    demo_time INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN
        ('open','acknowledged','escalated','false_alarm','auto_closed')),
    description TEXT,
    clock_skew INTEGER NOT NULL DEFAULT 0,
    enrich_attempts INTEGER NOT NULL DEFAULT 0,
    first_received_at TEXT, handled_at TEXT, archived_at TEXT, local_day TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_started ON incidents(started_at);
CREATE INDEX IF NOT EXISTS idx_incidents_site ON incidents(site_id, camera, started_at);
CREATE TABLE IF NOT EXISTS incident_media (
    incident_id TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('snapshot','clip')),
    site_id TEXT NOT NULL, path TEXT NOT NULL, bytes INTEGER NOT NULL,
    PRIMARY KEY (incident_id, kind)
);
CREATE TABLE IF NOT EXISTS motion_triggers (
    site_id TEXT NOT NULL, camera TEXT NOT NULL, at TEXT NOT NULL,
    UNIQUE (site_id, camera, at)
);
CREATE INDEX IF NOT EXISTS idx_motion_at ON motion_triggers(at);
-- Phone push per incident (Task 12b, R37/R40). One row per incident, created by the upsert that
-- first stored it as ALERT. pending -> sending -> sent | pending (retry) | failed.
CREATE TABLE IF NOT EXISTS pushes (
    incident_id TEXT PRIMARY KEY, site_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending','sending','sent','failed')),
    attempts INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
    next_attempt_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_status TEXT
);
CREATE INDEX IF NOT EXISTS idx_pushes_due ON pushes(state, next_attempt_at);
-- Incident archive (A2): a file left behind after the DB switched an incident's media to its
-- new home (archive, or back to media/ on a return). Deleted by the next mover pass.
CREATE TABLE IF NOT EXISTS archive_leftovers (
    incident_id TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (incident_id, path)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, incident_id TEXT, detail_json TEXT NOT NULL
);
"""

_MOTION_WINDOW = timedelta(seconds=10)
# Columns added after the first schema; ensured on open for existing databases.
_MIGRATIONS = (
    ("incidents", "clock_skew", "INTEGER NOT NULL DEFAULT 0"),
    ("sites", "clock_skew_s", "REAL"),
    ("incidents", "enrich_attempts", "INTEGER NOT NULL DEFAULT 0"),
    # Incident archive (A1): first_received_at is set once on insert and never overwritten;
    # handled_at is when the incident was last acknowledged, marked false alarm or auto-closed
    # (cleared on reopen); local_day is the site-local date of first_received_at.
    ("incidents", "first_received_at", "TEXT"),
    ("incidents", "handled_at", "TEXT"),
    ("incidents", "archived_at", "TEXT"),
    ("incidents", "local_day", "TEXT"),
)
# Created after the migrations, so they also work on databases that predate the columns.
_POST_MIGRATION_SQL = """
CREATE INDEX IF NOT EXISTS idx_incidents_archive ON incidents(archived_at, handled_at);
CREATE INDEX IF NOT EXISTS idx_incidents_day ON incidents(local_day, site_id);
CREATE INDEX IF NOT EXISTS idx_audit_incident ON audit(incident_id, id);
"""
# Statuses that start an incident's live window (handled_at is set).
HANDLED_STATUSES = frozenset({"acknowledged", "false_alarm", "auto_closed"})
# Shown under "Recently handled" on the Alerts page (auto_closed stays on Noise vs alerts).
RECENTLY_HANDLED_STATUSES = ("acknowledged", "false_alarm")
# Audit actions written by a guard's action on an incident (operator API).
GUARD_ACTIONS = ("acknowledge", "escalate", "false_alarm")
# Incidents the optional AI enricher may describe (Task 14).
# Never archived ones: archived media is not fetched without an audit row, and the service
# key writes none.
_ENRICHABLE = (
    "verdict IN ('ALERT','REVIEW') AND description IS NULL AND archived_at IS NULL "
    "AND EXISTS (SELECT 1 FROM "
    "incident_media m WHERE m.incident_id=incidents.incident_id AND m.kind='snapshot')"
)


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _dt_opt(value: str | None) -> datetime | None:
    return None if value is None else _dt(value)


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def local_day(at: datetime, timezone: str | None) -> str:
    """The site-local calendar date (YYYY-MM-DD) of an instant; bad or missing zone -> UTC."""
    return at.astimezone(_zone(timezone)).date().isoformat()


class UpsertResult(StrEnum):
    APPLIED = "applied"
    STALE = "stale"
    FORBIDDEN = "forbidden"


class Outcome(StrEnum):
    OK = "ok"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    VERDICT_CHANGED = "verdict_changed"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class StoredIncident:
    incident_id: str
    site_id: str
    camera: str
    seq: int
    verdict: Verdict
    priority: str
    labels: list[str]
    top_score: float
    rule_ids: list[str]
    reasons: list[str]
    frigate_event_ids: list[str]
    started_at: datetime
    updated_at: datetime
    ended_at: datetime | None
    condition_met_at: datetime | None
    received_at: datetime
    first_alert_received_at: datetime | None
    demo_time: bool
    status: str
    description: str | None
    first_received_at: datetime
    handled_at: datetime | None
    archived_at: datetime | None
    local_day: str
    clock_skew: bool = False


@dataclass(frozen=True)
class HandledIncident:
    incident: StoredIncident
    handled_by: str | None  # actor of the latest guard-action audit row
    reason: str | None  # the false-alarm reason from that row


@dataclass(frozen=True)
class StoredMedia:
    incident_id: str
    kind: str
    site_id: str
    path: str
    bytes: int


@dataclass(frozen=True)
class HeartbeatResult:
    previous_config_version: str | None
    previous_config_error: str | None
    config_version_changed: bool
    config_error_changed: bool


@dataclass
class NoiseMetrics:
    motion_triggers: int = 0
    alerts: int = 0
    reviews: int = 0
    dismissed: int = 0
    motion_only: int = 0
    by_site: dict[str, "NoiseMetrics"] = field(default_factory=lambda: {})


def _row_to_incident(r: sqlite3.Row) -> StoredIncident:
    return StoredIncident(
        incident_id=r["incident_id"],
        site_id=r["site_id"],
        camera=r["camera"],
        seq=r["seq"],
        verdict=Verdict(r["verdict"]),
        priority=r["priority"],
        labels=json.loads(r["labels_json"]),
        top_score=r["top_score"],
        rule_ids=json.loads(r["rule_ids_json"]),
        reasons=json.loads(r["reasons_json"]),
        frigate_event_ids=json.loads(r["frigate_event_ids_json"]),
        started_at=_dt(r["started_at"]),
        updated_at=_dt(r["updated_at"]),
        ended_at=_dt_opt(r["ended_at"]),
        condition_met_at=_dt_opt(r["condition_met_at"]),
        received_at=_dt(r["received_at"]),
        first_alert_received_at=_dt_opt(r["first_alert_received_at"]),
        demo_time=bool(r["demo_time"]),
        status=r["status"],
        description=r["description"],
        first_received_at=_dt(r["first_received_at"]),
        handled_at=_dt_opt(r["handled_at"]),
        archived_at=_dt_opt(r["archived_at"]),
        local_day=r["local_day"],
        clock_skew=bool(r["clock_skew"]),
    )


def _push_row(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "incident_id": r["incident_id"],
        "site_id": r["site_id"],
        "state": r["state"],
        "attempts": r["attempts"],
        "created_at": _dt(r["created_at"]),
        "next_attempt_at": _dt(r["next_attempt_at"]),
        "updated_at": _dt(r["updated_at"]),
        "last_status": r["last_status"],
    }


class Repository:
    def __init__(
        self,
        db_path: Path | str,
        clock: Clock,
        site_timezones: Mapping[str, str] | None = None,
    ) -> None:
        """`site_timezones` (site_id -> IANA zone) sets each incident's local_day; a site not in
        it uses the zone stored in the sites table, else UTC."""
        self._clock = clock
        self._site_timezones: dict[str, str] = dict(site_timezones or {})
        self._audit_listener: Callable[[dict[str, Any]], None] | None = None
        self._return_listener: Callable[[list[str]], None] | None = None
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            for table, column, decl in _MIGRATIONS:
                cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
                if column not in cols:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            self._conn.executescript(_POST_MIGRATION_SQL)
            with self._conn:
                self._backfill_archive_columns_locked()

    def _site_timezone_locked(self, site_id: str) -> str:
        tz = self._site_timezones.get(site_id)
        if tz is not None:
            return tz
        row = self._conn.execute(
            "SELECT timezone FROM sites WHERE site_id=?", (site_id,)
        ).fetchone()
        return row["timezone"] if row is not None else "UTC"

    def _backfill_archive_columns_locked(self) -> None:
        """One-off backfill for rows stored before the archive columns existed: only rows with
        no first_received_at. handled_at falls back to received_at (console real time, never the
        site-clock updated_at) for handled statuses."""
        rows = self._conn.execute(
            "SELECT incident_id, site_id, received_at, status FROM incidents "
            "WHERE first_received_at IS NULL"
        ).fetchall()
        for r in rows:
            day = local_day(_dt(r["received_at"]), self._site_timezone_locked(r["site_id"]))
            handled = r["received_at"] if r["status"] in HANDLED_STATUSES else None
            self._conn.execute(
                "UPDATE incidents SET first_received_at=received_at, local_day=?, "
                "handled_at=COALESCE(handled_at, ?) WHERE incident_id=?",
                (day, handled, r["incident_id"]),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def set_audit_listener(self, listener: Callable[[dict[str, Any]], None] | None) -> None:
        """Called (outside the DB lock) with every audit row after it is committed."""
        self._audit_listener = listener

    def set_return_listener(self, listener: Callable[[list[str]], None] | None) -> None:
        """Called (outside the DB lock, after commit) with the ids of archived incidents that a
        late upsert reopened, so their files can move back to media/ (the archive mover)."""
        self._return_listener = listener

    def _audit_locked(
        self,
        actor: str,
        action: str,
        incident_id: str | None,
        detail: dict[str, Any] | None,
        at: datetime,
    ) -> dict[str, Any]:
        cur = self._conn.execute(
            "INSERT INTO audit (at, actor, action, incident_id, detail_json) VALUES (?,?,?,?,?)",
            (_ts(at), actor, action, incident_id, json.dumps(detail or {})),
        )
        return {
            "id": cur.lastrowid,
            "at": at.astimezone(UTC),
            "actor": actor,
            "action": action,
            "incident_id": incident_id,
            "detail": detail or {},
        }

    def _notify(self, entries: list[dict[str, Any]]) -> None:
        if self._audit_listener is not None:
            for e in entries:
                self._audit_listener(e)

    # --- sites -------------------------------------------------------------
    def upsert_sites(self, sites: Iterable[SiteRecord]) -> None:
        with self._lock, self._conn:
            for s in sites:
                self._conn.execute(
                    "INSERT INTO sites (site_id, name, site_type, timezone) VALUES (?,?,?,?) "
                    "ON CONFLICT(site_id) DO UPDATE SET name=excluded.name, "
                    "site_type=excluded.site_type, timezone=excluded.timezone",
                    (s.site_id, s.name, s.site_type, s.timezone),
                )

    def list_sites(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sites ORDER BY site_id").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["last_heartbeat_at"] = _dt_opt(d["last_heartbeat_at"])
            d["cameras"] = json.loads(d.pop("cameras_json") or "{}")
            out.append(d)
        return out

    def record_heartbeat(self, hb: Heartbeat, at: datetime | None = None) -> HeartbeatResult:
        at = at if at is not None else self._clock.now()
        entries: list[dict[str, Any]] = []
        actor = f"system:{hb.site_id}"
        with self._lock, self._conn:
            prev = self._conn.execute(
                "SELECT config_version, config_error FROM sites WHERE site_id=?", (hb.site_id,)
            ).fetchone()
            pv = prev["config_version"] if prev else None
            pe = prev["config_error"] if prev else None
            skew = (hb.sent_at - at).total_seconds()  # site clock minus console clock
            self._conn.execute(
                "UPDATE sites SET last_heartbeat_at=?, cameras_json=?, config_version=?, "
                "config_error=?, clock_skew_s=? WHERE site_id=?",
                (
                    _ts(at),
                    json.dumps(hb.cameras),
                    hb.config_version,
                    hb.config_error,
                    skew,
                    hb.site_id,
                ),
            )
            if prev is not None and pv is not None and pv != hb.config_version:
                detail = {"from": pv, "to": hb.config_version}
                entries.append(self._audit_locked(actor, "rules updated", None, detail, at))
            if prev is not None and pe != hb.config_error:
                if hb.config_error is None:
                    entries.append(
                        self._audit_locked(actor, "config error cleared", None, {"from": pe}, at)
                    )
                else:
                    detail = {"from": pe, "to": hb.config_error}
                    entries.append(self._audit_locked(actor, "config error", None, detail, at))
        self._notify(entries)
        return HeartbeatResult(
            previous_config_version=pv,
            previous_config_error=pe,
            config_version_changed=pv != hb.config_version,
            config_error_changed=pe != hb.config_error,
        )

    # --- incidents ---------------------------------------------------------
    def upsert_incident(
        self,
        inc: IncidentUpsert,
        received_at: datetime | None = None,
        clamped: dict[str, str] | None = None,
    ) -> UpsertResult:
        """`clamped` = {field: original ISO} for times the ingest clamped (clock skew)."""
        return self.upsert_incident_push(inc, received_at, clamped, claim_push=False)[0]

    def upsert_incident_push(
        self,
        inc: IncidentUpsert,
        received_at: datetime | None = None,
        clamped: dict[str, str] | None = None,
        *,
        claim_push: bool,
    ) -> tuple[UpsertResult, bool]:
        """Upsert; with claim_push, also create the phone-push row (Task 12b) in the SAME
        transaction when this upsert is the one that first stored the incident as ALERT, so an
        ALERT is never committed without its push. Returns (result, push claimed)."""
        received_at = received_at if received_at is not None else self._clock.now()
        claimed = False
        values: dict[str, Any] = {
            "site_id": inc.site_id,
            "camera": inc.camera,
            "seq": inc.seq,
            "priority": inc.priority,
            "labels_json": json.dumps(inc.labels),
            "top_score": inc.top_score,
            "rule_ids_json": json.dumps(inc.rule_ids),
            "reasons_json": json.dumps(inc.reasons),
            "frigate_event_ids_json": json.dumps(inc.frigate_event_ids),
            "started_at": _ts(inc.started_at),
            "updated_at": _ts(inc.updated_at),
            "ended_at": None if inc.ended_at is None else _ts(inc.ended_at),
            "condition_met_at": (
                None if inc.condition_met_at is None else _ts(inc.condition_met_at)
            ),
            "demo_time": int(inc.demo_time),
        }
        entries: list[dict[str, Any]] = []
        returned: list[str] = []
        actor = f"system:{inc.site_id}"
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT seq, verdict, status, first_alert_received_at, site_id, clock_skew, "
                "archived_at FROM incidents WHERE incident_id=?",
                (inc.incident_id,),
            ).fetchone()
            owner = row["site_id"] if row is not None else self._media_owner_locked(inc.incident_id)
            if owner is not None and owner != inc.site_id:
                return UpsertResult.FORBIDDEN, False
            # Sticky: once any time of this incident was clamped, its times stay "approximate".
            values["clock_skew"] = int(bool(clamped) or (row is not None and row["clock_skew"]))
            if row is None:
                verdict = inc.verdict
                status = "auto_closed" if verdict is Verdict.DISMISSED else "open"
                first_alert = _ts(received_at) if verdict is Verdict.ALERT else None
                day = local_day(received_at, self._site_timezone_locked(inc.site_id))
                handled = _ts(received_at) if status in HANDLED_STATUSES else None
                cols = ["incident_id", "verdict", "status", "received_at"]
                vals: list[Any] = [inc.incident_id, verdict.value, status, _ts(received_at)]
                cols += ["first_received_at", "local_day", "handled_at"]
                vals += [_ts(received_at), day, handled]
                cols += ["first_alert_received_at", *values]
                vals += [first_alert, *values.values()]
                self._conn.execute(
                    f"INSERT INTO incidents ({','.join(cols)}) "
                    f"VALUES ({','.join('?' * len(cols))})",
                    vals,
                )
                entries.append(
                    self._audit_locked(
                        actor,
                        "incident created",
                        inc.incident_id,
                        {"verdict": verdict.value},
                        received_at,
                    )
                )
                result = UpsertResult.APPLIED
            elif inc.seq <= row["seq"]:
                return UpsertResult.STALE, False
            else:
                result = self._update_incident_locked(
                    inc, row, values, received_at, entries, returned
                )
            if claim_push and result is UpsertResult.APPLIED:
                claimed = self._claim_push_locked(inc.incident_id, received_at)
            if clamped:
                detail = {"fields": sorted(clamped), "original": clamped}
                entries.append(
                    self._audit_locked(
                        actor, "clock skew corrected", inc.incident_id, detail, received_at
                    )
                )
        self._notify(entries)
        if returned and self._return_listener is not None:
            self._return_listener(returned)
        return result, claimed

    def _update_incident_locked(
        self,
        inc: IncidentUpsert,
        row: sqlite3.Row,
        values: dict[str, Any],
        received_at: datetime,
        entries: list[dict[str, Any]],
        returned: list[str],
    ) -> UpsertResult:
        old_verdict = Verdict(row["verdict"])
        verdict = max_verdict(old_verdict, inc.verdict)
        status = row["status"]
        reopened_from: str | None = None
        if status == "auto_closed" and verdict is not Verdict.DISMISSED:
            status = "open"
        elif verdict.rank > old_verdict.rank and status in ("acknowledged", "false_alarm"):
            reopened_from, status = status, "open"
        first_alert = row["first_alert_received_at"]
        if first_alert is None and verdict is Verdict.ALERT:
            first_alert = _ts(received_at)
        values.pop("site_id")  # ownership is immutable
        sets = ["verdict", "status", "received_at", "first_alert_received_at", *values]
        params: list[Any] = [verdict.value, status, _ts(received_at), first_alert]
        params += list(values.values())
        if status != row["status"]:
            # The live window restarts on (auto-)close and is cleared on reopen.
            sets.append("handled_at")
            params.append(_ts(received_at) if status in HANDLED_STATUSES else None)
        self._conn.execute(
            f"UPDATE incidents SET {', '.join(f'{c}=?' for c in sets)} WHERE incident_id=?",
            [*params, inc.incident_id],
        )
        if row["archived_at"] is not None and status not in HANDLED_STATUSES:
            # A late upsert reopened an archived incident: it returns to the live queue in this
            # same transaction; its files move back to media/ after commit (return listener).
            self.unarchive_locked(inc.incident_id, inc.site_id, row["status"], received_at, entries)
            returned.append(inc.incident_id)
        if reopened_from is not None:
            detail = {
                "previous_status": reopened_from,
                "old_verdict": old_verdict.value,
                "new_verdict": verdict.value,
            }
            entries.append(
                self._audit_locked(
                    f"system:{inc.site_id}",
                    "incident reopened",
                    inc.incident_id,
                    detail,
                    received_at,
                )
            )
        if verdict is not old_verdict:
            detail = {"from": old_verdict.value, "to": verdict.value}
            entries.append(
                self._audit_locked(
                    f"system:{inc.site_id}",
                    "verdict raised",
                    inc.incident_id,
                    detail,
                    received_at,
                )
            )
        return UpsertResult.APPLIED

    # --- phone push state (Task 12b) ------------------------------------------------
    def claim_push(self, incident_id: str, alert_received_at: datetime) -> bool:
        """Create the incident's one push row (state pending). True exactly once.

        Only the upsert that first stored the incident as ALERT can claim it (its receive time
        is first_alert_received_at), so later upserts, guard actions, a raise of an older ALERT
        after push was switched on, and a restarted console never create a second push.
        Ingest uses upsert_incident_push(claim_push=True), which does this in its transaction.
        """
        with self._lock, self._conn:
            return self._claim_push_locked(incident_id, alert_received_at)

    def _claim_push_locked(self, incident_id: str, alert_received_at: datetime) -> bool:
        now = _ts(self._clock.now())
        cur = self._conn.execute(
            "INSERT INTO pushes (incident_id, site_id, state, attempts, created_at, "
            "next_attempt_at, updated_at) SELECT incident_id, site_id, 'pending', 0, ?, ?, ? "
            "FROM incidents WHERE incident_id=? AND verdict='ALERT' "
            "AND first_alert_received_at=? "
            "AND NOT EXISTS (SELECT 1 FROM pushes p WHERE p.incident_id=incidents.incident_id)",
            (now, now, now, incident_id, _ts(alert_received_at)),
        )
        return cur.rowcount == 1

    def get_push(self, incident_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM pushes WHERE incident_id=?", (incident_id,)
            ).fetchone()
        return None if r is None else _push_row(r)

    def begin_push_attempt(self, incident_id: str) -> int | None:
        """pending -> sending, atomically. Returns the attempt number, or None if the push is
        not pending (already sent, failed, or being sent): the guard against sending twice."""
        now = _ts(self._clock.now())
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE pushes SET state='sending', attempts=attempts+1, updated_at=? "
                "WHERE incident_id=? AND state='pending'",
                (now, incident_id),
            )
            if cur.rowcount != 1:
                return None
            r = self._conn.execute(
                "SELECT attempts FROM pushes WHERE incident_id=?", (incident_id,)
            ).fetchone()
            return int(r["attempts"])

    def finish_push(
        self, incident_id: str, state: str, status: str, retry_at: datetime | None = None
    ) -> None:
        """sending -> sent | failed | pending (retry_at = next attempt)."""
        now = self._clock.now()
        next_at = _ts(retry_at if retry_at is not None else now)
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE pushes SET state=?, last_status=?, next_attempt_at=?, updated_at=? "
                "WHERE incident_id=?",
                (state, status, next_at, _ts(now), incident_id),
            )

    def defer_push(self, incident_id: str, retry_at: datetime, status: str) -> bool:
        """Keep a pending push pending, due again at retry_at (e.g. its site queue was full).
        Returns True the first time this push is deferred for this status (audit once)."""
        with self._lock, self._conn:
            r = self._conn.execute(
                "SELECT last_status FROM pushes WHERE incident_id=? AND state='pending'",
                (incident_id,),
            ).fetchone()
            if r is None:
                return False
            self._conn.execute(
                "UPDATE pushes SET next_attempt_at=?, last_status=?, updated_at=? "
                "WHERE incident_id=? AND state='pending'",
                (_ts(retry_at), status, _ts(self._clock.now()), incident_id),
            )
            return r["last_status"] != status

    def fail_if_sending(self, incident_id: str, status: str) -> int | None:
        """sending -> failed (an attempt ended abnormally). Returns the attempt count if the
        row was in 'sending', else None."""
        now = _ts(self._clock.now())
        with self._lock, self._conn:
            r = self._conn.execute(
                "SELECT attempts FROM pushes WHERE incident_id=? AND state='sending'",
                (incident_id,),
            ).fetchone()
            if r is None:
                return None
            self._conn.execute(
                "UPDATE pushes SET state='failed', last_status=?, updated_at=? "
                "WHERE incident_id=? AND state='sending'",
                (status, now, incident_id),
            )
            return int(r["attempts"])

    def due_pushes(self, now: datetime, per_site: int = 16) -> list[dict[str, Any]]:
        """Due pending pushes, at most `per_site` per site (oldest due first within a site),
        so one flooding site cannot fill a sweep."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY site_id "
                "ORDER BY next_attempt_at, created_at, incident_id) AS rn FROM pushes "
                "WHERE state='pending' AND next_attempt_at<=?) WHERE rn<=? "
                "ORDER BY rn, next_attempt_at",
                (_ts(now), per_site),
            ).fetchall()
        return [_push_row(r) for r in rows]

    def pushes_in_state(self, state: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pushes WHERE state=? ORDER BY created_at", (state,)
            ).fetchall()
        return [_push_row(r) for r in rows]

    def get_incident(self, incident_id: str) -> StoredIncident | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM incidents WHERE incident_id=?", (incident_id,)
            ).fetchone()
        return None if r is None else _row_to_incident(r)

    def list_incidents(
        self,
        site_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[StoredIncident]:
        sql = "SELECT * FROM incidents WHERE 1=1"
        params: list[Any] = []
        if site_id is not None:
            sql += " AND site_id=?"
            params.append(site_id)
        if status is not None:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY started_at DESC, incident_id LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_incident(r) for r in rows]

    def query_incidents(
        self,
        *,
        status: str | None = None,
        verdicts: Collection[Verdict] | None = None,
        site_id: str | None = None,
        since: datetime | None = None,
        archived: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StoredIncident]:
        """Queue order: higher verdict rank first, then newest updated_at first.

        ``archived``: None returns both, False only live incidents, True only archived ones.
        """
        sql = "SELECT * FROM incidents WHERE 1=1"
        params: list[Any] = []
        if archived is not None:
            sql += " AND archived_at IS NOT NULL" if archived else " AND archived_at IS NULL"
        if status is not None:
            sql += " AND status=?"
            params.append(status)
        if verdicts:
            sql += f" AND verdict IN ({','.join('?' * len(verdicts))})"
            params += [v.value for v in verdicts]
        if site_id is not None:
            sql += " AND site_id=?"
            params.append(site_id)
        if since is not None:
            sql += " AND updated_at >= ?"
            params.append(_ts(since))
        sql += (
            " ORDER BY CASE verdict WHEN 'ALERT' THEN 2 WHEN 'REVIEW' THEN 1 ELSE 0 END DESC,"
            " updated_at DESC, incident_id LIMIT ? OFFSET ?"
        )
        params += [limit, offset]
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_incident(r) for r in rows]

    def _handled_rows(self, where: str, params: list[Any], order: str) -> list[HandledIncident]:
        """Incidents with who handled them and the false-alarm reason, both from the incident's
        latest guard-action audit row (None when no guard acted, e.g. auto-closed)."""
        actions = ",".join("?" * len(GUARD_ACTIONS))
        sql = (
            "SELECT i.*, a.actor AS handled_by, a.detail_json AS action_detail FROM incidents i "
            "LEFT JOIN audit a ON a.id = (SELECT MAX(id) FROM audit "
            f"WHERE incident_id=i.incident_id AND action IN ({actions})) "
            f"WHERE {where} ORDER BY {order}"
        )
        with self._lock:
            rows = self._conn.execute(sql, [*GUARD_ACTIONS, *params]).fetchall()
        out: list[HandledIncident] = []
        for r in rows:
            detail: dict[str, Any] = json.loads(r["action_detail"]) if r["action_detail"] else {}
            reason = detail.get("reason")
            out.append(
                HandledIncident(
                    _row_to_incident(r),
                    r["handled_by"],
                    reason if isinstance(reason, str) else None,
                )
            )
        return out

    def recently_handled(self, limit: int = 100) -> list[HandledIncident]:
        """Acknowledged and false-alarm incidents not yet archived, newest handled_at first.

        Who handled it and the false-alarm reason come from the incident's latest guard-action
        audit row.
        """
        statuses = ",".join("?" * len(RECENTLY_HANDLED_STATUSES))
        return self._handled_rows(
            f"i.status IN ({statuses}) AND i.archived_at IS NULL",
            [*RECENTLY_HANDLED_STATUSES, limit],  # the limit binds the trailing LIMIT ?
            "i.handled_at DESC, i.incident_id LIMIT ?",
        )

    # --- archive page (A4) ---------------------------------------------------
    def archive_day_counts(
        self, first_day: str, last_day: str, site_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Archived incidents per site-local day (``local_day``) in [first_day, last_day],
        split by verdict. Days with no archived incident are left out."""
        sql = (
            "SELECT local_day AS day, "
            "SUM(verdict='ALERT') AS alert, SUM(verdict='REVIEW') AS review, "
            "SUM(verdict='DISMISSED') AS dismissed FROM incidents "
            "WHERE archived_at IS NOT NULL AND local_day BETWEEN ? AND ?"
        )
        params: list[Any] = [first_day, last_day]
        if site_id is not None:
            sql += " AND site_id=?"
            params.append(site_id)
        sql += " GROUP BY local_day ORDER BY local_day"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "day": r["day"],
                "alert": int(r["alert"]),
                "review": int(r["review"]),
                "dismissed": int(r["dismissed"]),
            }
            for r in rows
        ]

    def archived_on_day(
        self, day: str, site_id: str | None = None, *, include_dismissed: bool = False
    ) -> list[HandledIncident]:
        """The archived incidents of one site-local day, in the order they arrived."""
        where = "i.archived_at IS NOT NULL AND i.local_day=?"
        params: list[Any] = [day]
        if site_id is not None:
            where += " AND i.site_id=?"
            params.append(site_id)
        if not include_dismissed:
            where += " AND i.verdict != 'DISMISSED'"
        return self._handled_rows(where, params, "i.first_received_at, i.incident_id")

    def record_archive_view(
        self,
        actor: str,
        incident_id: str,
        detail: dict[str, Any],
        at: datetime,
        within: timedelta,
    ) -> bool:
        """Write an ``archive viewed`` audit row unless this actor already has one for this
        incident newer than ``at - within``. Checked and written under one lock and transaction,
        so concurrent requests of one page view (detail, history, media ranges) write one row."""
        with self._lock, self._conn:
            r = self._conn.execute(
                "SELECT at FROM audit WHERE incident_id=? AND action='archive viewed' AND actor=? "
                "ORDER BY id DESC LIMIT 1",
                (incident_id, actor),
            ).fetchone()
            if r is not None and _dt(r["at"]) > at - within:
                return False
            entry = self._audit_locked(actor, "archive viewed", incident_id, detail, at)
        self._notify([entry])
        return True

    def incident_history(
        self, incident_id: str, exclude: Collection[str] = ()
    ) -> list[dict[str, Any]]:
        """The incident's audit rows, oldest first (exact id), minus the ``exclude`` actions."""
        sql = "SELECT * FROM audit WHERE incident_id=?"
        params: list[Any] = [incident_id]
        if exclude:
            sql += f" AND action NOT IN ({','.join('?' * len(exclude))})"
            params += list(exclude)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "id": r["id"],
                "at": _dt(r["at"]),
                "actor": r["actor"],
                "action": r["action"],
                "incident_id": r["incident_id"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]

    def open_incident_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT site_id, COUNT(*) AS n FROM incidents WHERE status='open' GROUP BY site_id"
            ).fetchall()
        return {r["site_id"]: r["n"] for r in rows}

    def open_verdicts_by_camera(self) -> dict[tuple[str, str], tuple[str, str]]:
        """(site_id, camera) -> (verdict, incident_id) of the open ALERT, else open REVIEW.

        When several are open at the top verdict, the newest by start time wins.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT site_id, camera, verdict, incident_id FROM incidents "
                "WHERE status='open' AND verdict IN ('ALERT','REVIEW') "
                "ORDER BY (verdict='ALERT'), started_at, incident_id"
            ).fetchall()
        return {(r["site_id"], r["camera"]): (r["verdict"], r["incident_id"]) for r in rows}

    def media_kinds(self, incident_ids: Collection[str]) -> dict[str, set[str]]:
        ids = list(incident_ids)
        if not ids:
            return {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT incident_id, kind FROM incident_media "
                f"WHERE incident_id IN ({','.join('?' * len(ids))})",
                ids,
            ).fetchall()
        out: dict[str, set[str]] = {}
        for r in rows:
            out.setdefault(r["incident_id"], set()).add(r["kind"])
        return out

    def latest_snapshot_by_camera(self) -> dict[tuple[str, str], str]:
        """(site_id, camera) -> incident_id of the newest incident with a stored snapshot."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT i.site_id, i.camera, i.incident_id FROM incidents i "
                "JOIN incident_media m ON m.incident_id=i.incident_id AND m.kind='snapshot' "
                "ORDER BY i.started_at, i.incident_id"
            ).fetchall()
        return {(r["site_id"], r["camera"]): r["incident_id"] for r in rows}

    def apply_guard_action(
        self,
        incident_id: str,
        *,
        action: str,
        new_status: str,
        actor: str,
        note: str,
        reason: str | None,
        seen_verdict: Verdict,
    ) -> tuple[Outcome, str | None]:
        """Set the status and write the audit row in one transaction.

        Returns (outcome, previous_status). Archived incidents are view-only (ARCHIVED, checked
        inside this transaction so it cannot race the archive mover). auto_closed incidents
        cannot be actioned (CONFLICT). R47: if the stored verdict is now higher than
        ``seen_verdict`` (the verdict the guard was looking at), nothing changes, the attempt
        is audited and VERDICT_CHANGED is returned, so an action can never land on a raise
        the guard did not see. The check and the update share one transaction.
        """
        at = self._clock.now()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT status, verdict, archived_at FROM incidents WHERE incident_id=?",
                (incident_id,),
            ).fetchone()
            if row is None:
                return Outcome.NOT_FOUND, None
            previous = row["status"]
            if row["archived_at"] is not None:
                return Outcome.ARCHIVED, previous
            if previous == "auto_closed":
                return Outcome.CONFLICT, previous
            stored = Verdict(row["verdict"])
            if stored.rank > seen_verdict.rank:
                detail = {
                    "attempted": action,
                    "seen_verdict": seen_verdict.value,
                    "verdict": stored.value,
                    "status": previous,
                }
                entry = self._audit_locked(
                    actor, "action refused: verdict changed", incident_id, detail, at
                )
                outcome = Outcome.VERDICT_CHANGED
            else:
                handled = _ts(at) if new_status in HANDLED_STATUSES else None
                self._conn.execute(
                    "UPDATE incidents SET status=?, handled_at=? WHERE incident_id=?",
                    (new_status, handled, incident_id),
                )
                detail = {
                    "note": note,
                    "reason": reason,
                    "previous_status": previous,
                    "verdict": stored.value,
                }
                entry = self._audit_locked(actor, action, incident_id, detail, at)
                outcome = Outcome.OK
        self._notify([entry])
        return outcome, previous

    # --- AI descriptions (Task 14) ------------------------------------------------
    def enrichment_pending(
        self, limit: int, max_attempts: int, received_since: datetime
    ) -> list[dict[str, Any]]:
        """REVIEW/ALERT incidents with a snapshot, no description and attempts left, received
        since `received_since`. ALERT before REVIEW, then newest first (R44), so a backlog never
        starves a fresh ALERT. Age and recency use received_at (the console's clock):
        started_at can be on a site's demo clock, hours away from real time."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT incident_id, verdict, started_at, enrich_attempts FROM incidents "
                f"WHERE {_ENRICHABLE} AND enrich_attempts < ? AND received_at >= ? "
                "ORDER BY CASE verdict WHEN 'ALERT' THEN 0 ELSE 1 END, received_at DESC, "
                "started_at DESC, incident_id LIMIT ?",
                (max_attempts, _ts(received_since), limit),
            ).fetchall()
        return [
            {
                "incident_id": r["incident_id"],
                "verdict": r["verdict"],
                "started_at": _dt(r["started_at"]).isoformat(),
                "attempts": r["enrich_attempts"],
            }
            for r in rows
        ]

    def is_enrichable(self, incident_id: str) -> bool:
        """The predicate claim_enrichment_attempt uses (attempt count aside): REVIEW/ALERT, a
        snapshot, no description yet."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT 1 FROM incidents WHERE incident_id=? AND {_ENRICHABLE}", (incident_id,)
            ).fetchone()
        return row is not None

    def claim_enrichment_attempt(self, incident_id: str, max_attempts: int) -> tuple[Outcome, int]:
        """Count one enricher attempt. CONFLICT when the incident is no longer eligible or has
        used all its attempts; the counter survives enricher restarts."""
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT enrich_attempts, {_ENRICHABLE} AS ok FROM incidents WHERE incident_id=?",
                (incident_id,),
            ).fetchone()
            if row is None:
                return Outcome.NOT_FOUND, 0
            if not row["ok"] or row["enrich_attempts"] >= max_attempts:
                return Outcome.CONFLICT, row["enrich_attempts"]
            attempt = row["enrich_attempts"] + 1
            self._conn.execute(
                "UPDATE incidents SET enrich_attempts=? WHERE incident_id=?",
                (attempt, incident_id),
            )
        return Outcome.OK, attempt

    def set_description(self, incident_id: str, text: str, model: str, actor: str) -> Outcome:
        """Store the AI description once (CONFLICT if one exists or the verdict is DISMISSED)
        and audit it in the same transaction."""
        at = self._clock.now()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT verdict, description FROM incidents WHERE incident_id=?", (incident_id,)
            ).fetchone()
            if row is None:
                return Outcome.NOT_FOUND
            if row["description"] is not None or row["verdict"] == Verdict.DISMISSED.value:
                return Outcome.CONFLICT
            self._conn.execute(
                "UPDATE incidents SET description=? WHERE incident_id=?", (text, incident_id)
            )
            detail = {"model": model, "chars": len(text), "verdict": row["verdict"]}
            entry = self._audit_locked(actor, "ai description added", incident_id, detail, at)
        self._notify([entry])
        return Outcome.OK

    # --- media -------------------------------------------------------------
    def save_media(self, incident_id: str, site_id: str, kind: str, path: str, nbytes: int) -> bool:
        """Claim ownership and record media atomically. False if another site owns the id."""
        with self._lock, self._conn:
            inc = self._conn.execute(
                "SELECT site_id FROM incidents WHERE incident_id=?", (incident_id,)
            ).fetchone()
            owner = inc["site_id"] if inc is not None else self._media_owner_locked(incident_id)
            if owner is not None and owner != site_id:
                return False
            self._conn.execute(
                "INSERT INTO incident_media (incident_id, kind, site_id, path, bytes) "
                "VALUES (?,?,?,?,?) ON CONFLICT(incident_id, kind) DO UPDATE SET "
                "path=excluded.path, bytes=excluded.bytes WHERE site_id=excluded.site_id",
                (incident_id, kind, site_id, path, nbytes),
            )
            return True

    def _media_owner_locked(self, incident_id: str) -> str | None:
        r = self._conn.execute(
            "SELECT site_id FROM incident_media WHERE incident_id=? LIMIT 1", (incident_id,)
        ).fetchone()
        return None if r is None else r["site_id"]

    def get_media(self, incident_id: str, kind: str) -> StoredMedia | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM incident_media WHERE incident_id=? AND kind=?",
                (incident_id, kind),
            ).fetchone()
        if r is None:
            return None
        return StoredMedia(r["incident_id"], r["kind"], r["site_id"], r["path"], r["bytes"])

    def media_owner(self, incident_id: str) -> str | None:
        """Site that owns an incident's media (or None when nothing is stored yet)."""
        with self._lock:
            r = self._conn.execute(
                "SELECT site_id FROM incident_media WHERE incident_id=? LIMIT 1", (incident_id,)
            ).fetchone()
        return None if r is None else r["site_id"]

    # --- incident archive (A2) ------------------------------------------------------
    def unarchive_locked(
        self,
        incident_id: str,
        site_id: str,
        previous_status: str,
        at: datetime,
        entries: list[dict[str, Any]],
    ) -> None:
        """Return an archived incident to the live queue. Caller holds the lock and the
        transaction (the reopening upsert). Media rows keep pointing at the archive files, which
        stay servable until the mover has copied them back to media/ (return_to_live)."""
        self._conn.execute(
            "UPDATE incidents SET archived_at=NULL WHERE incident_id=?", (incident_id,)
        )
        detail = {"previous_status": previous_status}
        entries.append(
            self._audit_locked(f"system:{site_id}", "archive returned", incident_id, detail, at)
        )

    def due_for_archive(
        self,
        now: datetime,
        windows: Mapping[str, int],
        default_hours: int,
        limit: int = 200,
    ) -> list[StoredIncident]:
        """Handled, not archived incidents whose handled_at + the site's window <= now. A site
        missing from `windows` uses `default_hours`. Oldest handled first."""
        sql = (
            "SELECT * FROM incidents WHERE archived_at IS NULL AND handled_at IS NOT NULL "
            f"AND status IN ({','.join('?' * len(HANDLED_STATUSES))}) AND handled_at <= "
        )
        params: list[Any] = sorted(HANDLED_STATUSES)
        items = sorted(windows.items())
        if items:
            sql += "CASE site_id " + " ".join("WHEN ? THEN ?" for _ in items) + " ELSE ? END"
            for site_id, hours in items:
                params += [site_id, _ts(now - timedelta(hours=hours))]
        else:
            sql += "?"
        params.append(_ts(now - timedelta(hours=default_hours)))
        sql += " ORDER BY handled_at, incident_id LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_incident(r) for r in rows]

    def list_media(self, incident_id: str) -> list[StoredMedia]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM incident_media WHERE incident_id=? ORDER BY kind", (incident_id,)
            ).fetchall()
        return [
            StoredMedia(r["incident_id"], r["kind"], r["site_id"], r["path"], r["bytes"])
            for r in rows
        ]

    def _switch_media_locked(self, incident_id: str, kind: str, new_path: str) -> None:
        """Point one media row at new_path; the old file becomes a leftover to delete."""
        r = self._conn.execute(
            "SELECT path FROM incident_media WHERE incident_id=? AND kind=?", (incident_id, kind)
        ).fetchone()
        if r is None:
            return
        if r["path"] != new_path:
            self._conn.execute(
                "INSERT OR IGNORE INTO archive_leftovers (incident_id, path) VALUES (?,?)",
                (incident_id, r["path"]),
            )
            self._conn.execute(
                "UPDATE incident_media SET path=? WHERE incident_id=? AND kind=?",
                (new_path, incident_id, kind),
            )
        # A file that is referenced again must never be deleted as a leftover.
        self._conn.execute("DELETE FROM archive_leftovers WHERE path=?", (new_path,))

    def mark_archived(
        self,
        incident_id: str,
        paths: Mapping[str, str],
        at: datetime,
        *,
        handled_at: datetime | None = None,
    ) -> bool:
        """One transaction: point the media rows ({kind: archive path}) at the archive copies
        and set archived_at. False (nothing changes) if the incident is gone, already archived,
        no longer handled, or (when given) handled again since it was selected."""
        with self._lock, self._conn:
            r = self._conn.execute(
                "SELECT status, handled_at, archived_at FROM incidents WHERE incident_id=?",
                (incident_id,),
            ).fetchone()
            if (
                r is None
                or r["archived_at"] is not None
                or r["handled_at"] is None
                or r["status"] not in HANDLED_STATUSES
                or (handled_at is not None and r["handled_at"] != _ts(handled_at))
            ):
                return False
            for kind, path in paths.items():
                self._switch_media_locked(incident_id, kind, path)
            self._conn.execute(
                "UPDATE incidents SET archived_at=? WHERE incident_id=?", (_ts(at), incident_id)
            )
            return True

    def set_media_path(self, incident_id: str, kind: str, old_path: str, new_path: str) -> bool:
        """Move one media row from old_path to new_path (the old file becomes a leftover).
        False if the row no longer points at old_path."""
        with self._lock, self._conn:
            r = self._conn.execute(
                "SELECT 1 FROM incident_media WHERE incident_id=? AND kind=? AND path=?",
                (incident_id, kind, old_path),
            ).fetchone()
            if r is None:
                return False
            self._switch_media_locked(incident_id, kind, new_path)
            return True

    def archived_with_source_left(self, limit: int = 200) -> list[tuple[str, str]]:
        """(incident_id, stale path) pairs: files a crash left behind after the DB already
        pointed the incident's media elsewhere (archive moves and returns alike)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT incident_id, path FROM archive_leftovers ORDER BY incident_id, path "
                "LIMIT ?",
                (limit,),
            ).fetchall()
        return [(r["incident_id"], r["path"]) for r in rows]

    def leftovers_for(self, incident_id: str) -> list[str]:
        """Leftover file paths recorded for one incident."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT path FROM archive_leftovers WHERE incident_id=? ORDER BY path",
                (incident_id,),
            ).fetchall()
        return [str(r["path"]) for r in rows]

    def clear_leftover(self, incident_id: str, path: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM archive_leftovers WHERE incident_id=? AND path=?", (incident_id, path)
            )

    def is_media_path_referenced(self, path: str) -> bool:
        with self._lock:
            r = self._conn.execute(
                "SELECT 1 FROM incident_media WHERE path=? LIMIT 1", (path,)
            ).fetchone()
        return r is not None

    def live_with_archived_media(self, archive_prefix: str, limit: int = 200) -> list[str]:
        """Ids of live (not archived) incidents with a media row still under the archive
        folder: a return to the live queue whose file move has not finished yet."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT m.incident_id FROM incident_media m JOIN incidents i "
                "ON i.incident_id=m.incident_id WHERE i.archived_at IS NULL "
                "AND substr(m.path, 1, ?)=? ORDER BY m.incident_id LIMIT ?",
                (len(archive_prefix), archive_prefix, limit),
            ).fetchall()
        return [str(r["incident_id"]) for r in rows]

    def due_for_removal(self, cutoff: datetime, limit: int = 200) -> list[StoredIncident]:
        """Archived incidents first received before cutoff (now - RETENTION_DAYS)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM incidents WHERE archived_at IS NOT NULL "
                "AND first_received_at < ? ORDER BY first_received_at, incident_id LIMIT ?",
                (_ts(cutoff), limit),
            ).fetchall()
        return [_row_to_incident(r) for r in rows]

    def remove_incidents(
        self, incident_ids: Collection[str], at: datetime, cutoff: datetime
    ) -> list[str]:
        """Remove the incidents still due, in one transaction, before any file is touched
        (Ruling F-2). Inside it: re-check each one is still archived and first received before
        cutoff (a late upsert may have reopened it mid-pass), record its media paths in
        archive_leftovers, delete its media, push and incident rows, and write one
        `archive removed` audit row (actor system). Returns the ids removed: only their files
        may be deleted, each leftover row cleared once its file is gone (Ruling A2-1), so a
        failed delete is retried on later passes."""
        asked = list(incident_ids)
        if not asked:
            return []
        with self._lock, self._conn:
            marks = ",".join("?" * len(asked))
            rows = self._conn.execute(
                f"SELECT incident_id FROM incidents WHERE incident_id IN ({marks}) "
                "AND archived_at IS NOT NULL AND first_received_at < ?",
                [*asked, _ts(cutoff)],
            ).fetchall()
            still = {str(r["incident_id"]) for r in rows}
            ids = [i for i in asked if i in still]
            if not ids:
                return []
            marks = ",".join("?" * len(ids))
            self._conn.execute(
                "INSERT OR IGNORE INTO archive_leftovers (incident_id, path) "
                f"SELECT incident_id, path FROM incident_media WHERE incident_id IN ({marks})",
                ids,
            )
            for table in ("incident_media", "pushes", "incidents"):
                self._conn.execute(f"DELETE FROM {table} WHERE incident_id IN ({marks})", ids)
            detail = {"count": len(ids), "incident_ids": ids}
            entry = self._audit_locked("system", "archive removed", None, detail, at)
        self._notify([entry])
        return ids

    def purge_audit(self, cutoff: datetime) -> int:
        """Delete audit rows older than cutoff. Returns the number deleted."""
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM audit WHERE at < ?", (_ts(cutoff),)).rowcount

    # --- motion ------------------------------------------------------------
    def add_motion(self, batch: MotionTriggerBatch) -> int:
        """Insert triggers, ignoring duplicates. Returns the number newly inserted."""
        with self._lock, self._conn:
            before = self._conn.total_changes
            self._conn.executemany(
                "INSERT OR IGNORE INTO motion_triggers (site_id, camera, at) VALUES (?,?,?)",
                [(batch.site_id, batch.camera, _ts(t)) for t in batch.trigger_times],
            )
            return self._conn.total_changes - before

    # --- audit -------------------------------------------------------------
    def add_audit(
        self,
        actor: str,
        action: str,
        incident_id: str | None = None,
        detail: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> None:
        at = at if at is not None else self._clock.now()
        with self._lock, self._conn:
            entry = self._audit_locked(actor, action, incident_id, detail, at)
        self._notify([entry])

    def list_audit(
        self,
        limit: int = 200,
        since: datetime | None = None,
        action: str = "",
        actor: str = "",
        incident: str = "",
    ) -> list[dict[str, Any]]:
        """Newest first. `action` is an exact match; `actor` and `incident` are case-insensitive
        substrings. All filters run in SQL before the limit so busy rows cannot hide older ones."""
        where: list[str] = []
        params: list[Any] = []
        if since is not None:
            where.append("at >= ?")
            params.append(_ts(since))
        if action:
            where.append("action = ?")
            params.append(action)
        if actor:
            where.append("instr(lower(actor), ?) > 0")
            params.append(actor.lower())
        if incident:
            where.append("instr(lower(COALESCE(incident_id, '')), ?) > 0")
            params.append(incident.lower())
        sql = "SELECT * FROM audit"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "id": r["id"],
                "at": _dt(r["at"]),
                "actor": r["actor"],
                "action": r["action"],
                "incident_id": r["incident_id"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]

    def audit_actions(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT action FROM audit ORDER BY action"
            ).fetchall()
        return [str(r["action"]) for r in rows]

    # --- metrics -----------------------------------------------------------
    def noise_metrics(
        self,
        site_id: str | None,
        since: datetime,
        until: datetime,
        *,
        time_column: Literal["started_at", "first_received_at"] = "started_at",
        include_until: bool = False,
    ) -> NoiseMetrics:
        """Counts over [since, until), or [since, until] with ``include_until`` (the live
        windows end at "now", and something received at now is inside them). Incidents are
        picked by ``time_column``: started_at (the site's clock, the Noise vs alerts page) or
        first_received_at (the console's real receive time, used for the live windows).
        Motion-only matching always uses started_at."""
        if time_column not in ("started_at", "first_received_at"):
            raise ValueError(f"unknown time column: {time_column!r}")
        col = time_column
        margin = _MOTION_WINDOW
        site_clause = "" if site_id is None else " AND site_id=?"
        site_params: list[Any] = [] if site_id is None else [site_id]
        with self._lock:
            incs = self._conn.execute(
                f"SELECT site_id, camera, verdict, started_at, {col} AS picked_at FROM incidents "
                f"WHERE {col} >= ? AND {col} < ?{site_clause}",
                [_ts(since - margin), _ts(until + margin), *site_params],
            ).fetchall()
            trigs = self._conn.execute(
                "SELECT site_id, camera, at FROM motion_triggers "
                f"WHERE at >= ? AND at {'<=' if include_until else '<'} ?{site_clause}",
                [_ts(since), _ts(until), *site_params],
            ).fetchall()
        total = NoiseMetrics()
        by_site: dict[str, NoiseMetrics] = {}

        def bucket(sid: str) -> NoiseMetrics:
            return by_site.setdefault(sid, NoiseMetrics())

        times: dict[tuple[str, str], list[datetime]] = {}
        lo, hi = _ts(since), _ts(until)
        for r in incs:
            times.setdefault((r["site_id"], r["camera"]), []).append(_dt(r["started_at"]))
            if not (
                lo <= r["picked_at"]
                and (r["picked_at"] <= hi if include_until else r["picked_at"] < hi)
            ):
                continue
            field_name = {"ALERT": "alerts", "REVIEW": "reviews", "DISMISSED": "dismissed"}[
                r["verdict"]
            ]
            for m in (total, bucket(r["site_id"])):
                setattr(m, field_name, getattr(m, field_name) + 1)
        for r in trigs:
            at = _dt(r["at"])
            near = any(abs(at - t) <= margin for t in times.get((r["site_id"], r["camera"]), []))
            for m in (total, bucket(r["site_id"])):
                m.motion_triggers += 1
                if not near:
                    m.motion_only += 1
        if site_id is None:
            total.by_site = by_site
        return total

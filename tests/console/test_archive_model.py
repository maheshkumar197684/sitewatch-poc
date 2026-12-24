"""Task A1: archive data model, site live windows, and the sites API fields."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.db import Repository
from sitewatch.console.settings import (
    DEFAULT_WINDOW_HOURS,
    PACKAGE_WINDOWS,
    RETENTION_DAYS,
    ConsoleSettings,
    load_sites,
)
from sitewatch.contracts import IncidentUpsert, Verdict
from tests.conftest import FakeClock, valid_incident_kwargs
from tests.console.conftest import OPERATOR_PASSWORD

T0 = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)


def _sites_yaml(tmp_path: Path, *entries: dict[str, Any]) -> Path:
    lines = ["sites:"]
    for i, extra in enumerate(entries):
        lines += [f"  - site_id: s{i}", "    timezone: UTC"]
        lines += [f"    {k}: {v}" for k, v in extra.items()]
    path = tmp_path / "sites.yaml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _repo(tz: dict[str, str] | None = None) -> Repository:
    return Repository(":memory:", FakeClock(T0), site_timezones=tz)


def _upsert(repo: Repository, at: datetime, **over: Any) -> None:
    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(**over)), at)


def test_constants() -> None:
    assert PACKAGE_WINDOWS == {"alert": 12, "pro": 24, "guarded": 24}
    assert DEFAULT_WINDOW_HOURS == 24
    assert RETENTION_DAYS == 730


def test_archive_dir(tmp_path: Path) -> None:
    s = ConsoleSettings(data_dir=tmp_path / "data", sites_file=tmp_path / "sites.yaml")
    assert s.archive_dir == tmp_path / "data" / "archive"


def test_package_sets_window(tmp_path: Path) -> None:
    sites = load_sites(
        _sites_yaml(tmp_path, {"package": "alert"}, {"package": "pro"}, {"package": "guarded"}, {})
    )
    assert [s.live_window_hours for s in sites] == [12, 24, 24, 24]
    assert [s.package for s in sites] == ["alert", "pro", "guarded", None]
    assert all(s.window_error is None for s in sites)


def test_live_window_overrides_package(tmp_path: Path) -> None:
    (site,) = load_sites(_sites_yaml(tmp_path, {"package": "pro", "live_window_hours": 12}))
    assert site.live_window_hours == 12 and site.window_error is None


def test_invalid_window_is_reported(tmp_path: Path) -> None:
    bad_hours, bad_pkg = load_sites(
        _sites_yaml(tmp_path, {"package": "pro", "live_window_hours": 6}, {"package": "gold"})
    )
    assert bad_hours.live_window_hours == 24
    assert bad_hours.window_error == "live_window_hours must be 12 or 24"
    assert bad_pkg.live_window_hours == 24
    assert bad_pkg.window_error == "unknown package 'gold'"


def test_invalid_window_falls_back_to_alert_package_default(tmp_path: Path) -> None:
    (site,) = load_sites(_sites_yaml(tmp_path, {"package": "alert", "live_window_hours": 48}))
    assert site.live_window_hours == 12
    assert site.window_error == "live_window_hours must be 12 or 24"


def test_first_received_at_set_once() -> None:
    repo = _repo()
    _upsert(repo, T0, seq=1, verdict="REVIEW")
    later = T0 + timedelta(minutes=5)
    _upsert(repo, later, seq=2, verdict="REVIEW")
    inc = repo.get_incident("inc-1")
    assert inc is not None
    assert inc.first_received_at == T0
    assert inc.received_at == later
    assert inc.archived_at is None


def test_local_day_uses_site_timezone_across_dst() -> None:
    repo = _repo({"site-a": "America/Chicago"})
    _upsert(repo, datetime(2027, 3, 14, 7, 30, tzinfo=UTC), incident_id="i1")  # 1:30 AM CST
    _upsert(repo, datetime(2027, 3, 15, 4, 59, tzinfo=UTC), incident_id="i2")  # 11:59 PM CDT
    i1, i2 = repo.get_incident("i1"), repo.get_incident("i2")
    assert i1 is not None and i2 is not None
    assert i1.local_day == "2027-03-14"
    assert i2.local_day == "2027-03-14"


def test_local_day_unknown_site_uses_utc() -> None:
    repo = _repo({"other": "America/Chicago"})
    _upsert(repo, datetime(2027, 3, 15, 4, 59, tzinfo=UTC))
    inc = repo.get_incident("inc-1")
    assert inc is not None and inc.local_day == "2027-03-15"


def _act(repo: Repository, iid: str, action: str, status: str) -> None:
    repo.apply_guard_action(
        iid,
        action=action,
        new_status=status,
        actor="op",
        note="",
        reason="other" if action == "false_alarm" else None,
        seen_verdict=Verdict.ALERT,
    )


def test_handled_at_set_by_acknowledge_and_false_alarm_not_escalate() -> None:
    clock = FakeClock(T0)
    repo = Repository(":memory:", clock)
    for iid in ("ack", "fa", "esc"):
        _upsert(repo, T0, incident_id=iid)
    clock.advance(600)
    _act(repo, "ack", "acknowledge", "acknowledged")
    _act(repo, "fa", "false_alarm", "false_alarm")
    _act(repo, "esc", "escalate", "escalated")
    ack, fa, esc = (repo.get_incident(i) for i in ("ack", "fa", "esc"))
    assert ack is not None and fa is not None and esc is not None
    assert ack.handled_at == T0 + timedelta(seconds=600)
    assert fa.handled_at == T0 + timedelta(seconds=600)
    assert esc.handled_at is None


def test_escalate_after_acknowledge_clears_handled_at() -> None:
    repo = _repo()
    _upsert(repo, T0)
    _act(repo, "inc-1", "acknowledge", "acknowledged")
    acked = repo.get_incident("inc-1")
    assert acked is not None and acked.handled_at is not None
    _act(repo, "inc-1", "escalate", "escalated")
    inc = repo.get_incident("inc-1")
    assert inc is not None and inc.status == "escalated" and inc.handled_at is None


def test_handled_at_set_when_inserted_auto_closed() -> None:
    repo = _repo()
    _upsert(repo, T0, verdict="DISMISSED")
    inc = repo.get_incident("inc-1")
    assert inc is not None
    assert inc.status == "auto_closed" and inc.handled_at == T0


def test_auto_closed_reopened_by_update_clears_handled_at() -> None:
    repo = _repo()
    _upsert(repo, T0, seq=1, verdict="DISMISSED")
    _upsert(repo, T0 + timedelta(minutes=1), seq=2, verdict="REVIEW")
    inc = repo.get_incident("inc-1")
    assert inc is not None and inc.status == "open" and inc.handled_at is None


def test_reopen_clears_handled_at() -> None:
    repo = _repo()
    _upsert(repo, T0, seq=1, verdict="REVIEW")
    repo.apply_guard_action(
        "inc-1",
        action="acknowledge",
        new_status="acknowledged",
        actor="op",
        note="",
        reason=None,
        seen_verdict=Verdict.REVIEW,
    )
    acked = repo.get_incident("inc-1")
    assert acked is not None and acked.handled_at is not None
    _upsert(repo, T0 + timedelta(minutes=2), seq=2, verdict="ALERT")
    inc = repo.get_incident("inc-1")
    assert inc is not None
    assert inc.status == "open" and inc.handled_at is None


def test_migration_backfills_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE sites (site_id TEXT PRIMARY KEY, name TEXT NOT NULL, site_type TEXT NOT NULL,"
        " timezone TEXT NOT NULL, last_heartbeat_at TEXT, cameras_json TEXT, config_version TEXT,"
        " config_error TEXT);"
        "CREATE TABLE incidents (incident_id TEXT PRIMARY KEY, site_id TEXT NOT NULL,"
        " camera TEXT NOT NULL, seq INTEGER NOT NULL, verdict TEXT NOT NULL,"
        " priority TEXT NOT NULL, labels_json TEXT NOT NULL, top_score REAL NOT NULL,"
        " rule_ids_json TEXT NOT NULL, reasons_json TEXT NOT NULL,"
        " frigate_event_ids_json TEXT NOT NULL, started_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL, ended_at TEXT, condition_met_at TEXT,"
        " received_at TEXT NOT NULL, first_alert_received_at TEXT, demo_time INTEGER NOT NULL,"
        " status TEXT NOT NULL, description TEXT);"
    )
    row = (
        "INSERT INTO incidents VALUES (?, 'site-a', 'front', 1, 'ALERT', 'high', '[]', 0.9, '[]',"
        " '[]', '[]', ?, ?, NULL, NULL, ?, NULL, 0, ?, NULL)"
    )
    upd = "2027-03-15T04:00:00.000000+00:00"
    rec = "2027-03-15T04:59:00.000000+00:00"
    conn.execute(row, ("acked", upd, upd, rec, "acknowledged"))
    conn.execute(row, ("open1", upd, upd, rec, "open"))
    conn.execute(row, ("auto1", upd, upd, rec, "auto_closed"))
    conn.commit()
    conn.close()
    repo = Repository(path, FakeClock(T0), site_timezones={"site-a": "America/Chicago"})
    acked, open1, auto1 = (repo.get_incident(i) for i in ("acked", "open1", "auto1"))
    assert acked is not None and open1 is not None and auto1 is not None
    received = datetime(2027, 3, 15, 4, 59, tzinfo=UTC)
    assert acked.first_received_at == received
    assert acked.local_day == "2027-03-14"
    # From received_at (console real time), not updated_at (site clock, 59 minutes earlier).
    assert acked.handled_at == received
    assert auto1.handled_at == received
    assert open1.handled_at is None
    assert open1.archived_at is None
    indexes = {r["name"] for r in repo._conn.execute("PRAGMA index_list(incidents)")}  # pyright: ignore[reportPrivateUsage]
    assert {"idx_incidents_archive", "idx_incidents_day"} <= indexes
    repo.close()
    # Reopening the same file does not rewrite what is already backfilled.
    again = Repository(path, FakeClock(T0))
    inc = again.get_incident("acked")
    assert inc is not None and inc.local_day == "2027-03-14"
    again.close()


def test_sites_api_reports_window(
    settings: ConsoleSettings, clock: FakeClock, key_hashes: dict[str, str]
) -> None:
    extra = {
        "warehouse-a": ["    package: alert"],
        "construction-b": ["    package: pro", "    live_window_hours: 12"],
        "retail-c": ["    package: gold"],
        "care-d": [],
    }
    lines = ["sites:"]
    for s, more in extra.items():
        lines += [
            f"  - site_id: {s}",
            f"    name: {s}",
            "    timezone: UTC",
            f"    key_hash: '{key_hashes.get(s, '')}'",
            *more,
        ]
    settings.sites_file.write_text("\n".join(lines), encoding="utf-8")
    from sitewatch.console.app import create_app

    app: FastAPI = create_app(settings, clock)
    c = TestClient(app)
    login = c.post("/login", data={"user": "op", "password": OPERATOR_PASSWORD})
    assert login.status_code in (200, 303)
    items = {s["site_id"]: s for s in c.get("/api/v1/sites").json()}
    assert items["warehouse-a"]["live_window_hours"] == 12
    assert items["warehouse-a"]["package"] == "alert"
    assert items["warehouse-a"]["window_error"] is None
    assert items["construction-b"]["live_window_hours"] == 12
    assert items["retail-c"]["live_window_hours"] == 24
    assert items["retail-c"]["window_error"] == "unknown package 'gold'"
    assert items["care-d"]["live_window_hours"] == 24
    assert items["care-d"]["package"] is None
